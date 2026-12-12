"""Seal accepted Blender shots and publish a restored dataset only after verification."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from PIL import Image

from backend import gallery_character_render as renderer
from backend.gallery_character_dataset import MARKER, absolute
from backend.gallery_library import GalleryError, _digest, validate_training_caption, validate_training_source
from backend.gallery_prompts import assemble_prompts, gallery_rules
from backend.gallery_training import has_verified_model_pair, installed_training_models, training_problems

ARCHIVE = "dataset-archive.json"
FORMAT = 1
LEGACY_TOOLS = ("replay_dataset.py", "render_character_dataset.py", "native_action.py", "native_toon.py",
                "render_actions.py", "character_catalogue.py", "frame_qa.py")
TOOLS = (*LEGACY_TOOLS, "aegis_parts.py")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def local_name(name, suffix):
    if not isinstance(name, str) or Path(name).name != name or Path(name).suffix.lower() != suffix:
        raise GalleryError(f"Expected a flat {suffix} filename, got {name!r}")
    return name


def pixel_hash(path):
    with path.open("rb") as header:
        if header.read(25)[24:] != b"\x08":
            raise GalleryError(f"Only 8-bit PNG renders can be verified: {path.name}")
    with Image.open(path) as image:
        rgba = image.convert("RGBA")
        size = f"{rgba.width}x{rgba.height}:RGBA8\n".encode()
        return hashlib.sha256(size + rgba.tobytes()).hexdigest()


def renderer_files():
    return {name: _digest(renderer.TOOLS / name) for name in TOOLS}


def renderer_id(hashes):
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


def matches_installed_renderer(archive, hashes):
    if hashes == renderer_files():
        return True
    # Windows release checkouts can change line endings without changing the
    # renderer. Verify the original archive bytes before comparing source text.
    for name, expected in hashes.items():
        saved = archive / "renderer" / name
        if not saved.is_file() or _digest(saved) != expected:
            return False
        if saved.read_text(encoding="utf-8") != (renderer.TOOLS / name).read_text(encoding="utf-8"):
            return False
    return True


def stamp(path):
    stat = path.stat()
    return {"bytes": stat.st_size, "mtime": stat.st_mtime_ns}


def cape_selection(source, setup):
    variant = setup.get("capeVariant")
    if not variant:
        return None
    # Existing cape-off batches stored a selection receipt beside their output.
    # Load its data, never execute an archived Python helper.
    spec = setup.get("capeSelection")
    if not spec:
        receipt = source / "cape-geometry.json"
        if not receipt.is_file():
            receipt = source.parent / "cape-geometry.json"
        if not receipt.is_file():
            raise GalleryError("The original cape selection receipt (cape-geometry.json) is missing.")
        mesh = read_json(receipt)[variant["mesh"]]
        islands = [row for row in mesh["candidate"] if row["cape"] >= .9 * row["v"] and row["meanWeight"] >= .65]
        spec = {"mesh": variant["mesh"], "meshVertices": mesh["vertices"],
                "vertices": sorted(index for row in islands for index in row["ids"])}
    indices = spec["vertices"]
    if (spec["mesh"] != variant["mesh"] or len(indices) != variant["vertexCount"]
            or hashlib.sha256(json.dumps(indices).encode()).hexdigest() != variant["selectionSha256"]):
        raise GalleryError("The cape selection does not match the original render receipt.")
    return spec


def destination(payload, source, key):
    result = absolute(payload.get(key), key)
    if result.exists() or not result.parent.is_dir():
        raise GalleryError("Choose a new folder name under an existing directory.")
    if result.is_relative_to(source) or source.is_relative_to(result):
        raise GalleryError("Choose a destination separate from the input folder.")
    return result


def run_blender(blender, request, work, on_progress, cancelled, tools=renderer.TOOLS):
    file = work / "request.json"
    log = work / "blender.log"
    write_json(file, request)
    try:
        return renderer._run_blender(
            [str(blender), "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "10",
             "--python", str(tools / "replay_dataset.py"), "--", str(file)],
            log, on_progress, cancelled, idle_timeout=True,
        )
    except GalleryError as error:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        actionable = next((line for line in reversed(lines) if line.startswith(
            ("ValueError:", "KeyError:", "RuntimeError:", "Error: Parse errors"))), None)
        raise GalleryError(actionable or str(error).split(" See ", 1)[0]) from error


def trusted_shader_receipts(library):
    return library.directory / "sealed-shaders"


def text_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def seal(library, payload, *, on_progress, cancelled):
    dataset = absolute(payload.get("datasetFolder"), "dataset folder")
    archive = destination(payload, dataset, "archiveFolder")
    manifest = read_json(dataset / MARKER)
    if not manifest.get("complete"):
        raise GalleryError("Finish the render before sealing this dataset.")
    signature = manifest["signature"]
    setup = signature["setup"]
    model = absolute(signature["model"], "original Blender file")
    if stamp(model) != signature["source"]:
        raise GalleryError("The Blender file has changed since this batch was rendered.")
    shader = renderer._toon_module() if setup["toon"] else None
    if setup["toon"] and (shader is None or stamp(shader) != signature["toon"]):
        raise GalleryError("Set the original trusted Toon script before sealing the batch.")
    files = {item["path"]: item for action in manifest["actions"].values() for item in action["files"]
             if item["caption"] and Path(item["path"]).name == item["path"]}
    wanted = payload.get("assetIds")
    if wanted is not None and (not isinstance(wanted, list) or not wanted or not all(isinstance(i, str) for i in wanted)):
        raise GalleryError("Select at least one image, or seal the whole dataset.")
    selected = set(wanted) if wanted is not None else None
    caption_options = payload.get("options") or {}
    if not isinstance(caption_options, dict):
        raise GalleryError("Training caption rules must be an object.")
    options = {"trigger": setup["trigger"], **caption_options, "mode": "train"}
    settings = library.get_settings()
    rules = gallery_rules(settings)
    installed = None
    shots = []
    batches = {}
    matched = set()
    copy_hash = _digest(model)
    with TemporaryDirectory(dir=archive.parent, prefix=".seal-") as temporary:
        work = Path(temporary)
        package = work / "archive"
        package.mkdir()
        for name, item in files.items():
            if selected is not None and item["sha256"] not in selected:
                continue
            matched.add(item["sha256"])
            if cancelled.is_set():
                raise renderer.RenderCancelled()
            path = dataset / local_name(name, ".png")
            validate_training_source(path, batches, blender=True)
            row = read_json(path.with_suffix(".json"))
            if row["recipe"]["signature"] != signature or row["sha256"] != item["sha256"]:
                raise GalleryError(f"Original and render receipt disagree: {name}")
            if geometry := row["recipe"]["rule"].get("sourceFull"):
                base = read_json((dataset / local_name(geometry, ".png")).with_suffix(".json"))
                row["geometryBase"] = {"rule": base["recipe"]["rule"], "size": base["shot"]["size"]}
            source_text = path.with_suffix(".txt").read_bytes().decode("utf-8")
            try:
                record = library.asset(item["sha256"])
            except KeyError:
                record = {"id": item["sha256"], "caption": source_text.rstrip("\r\n")}
            record = library.training_record(record, source=path)
            rendered = assemble_prompts(record, options=options, rules=rules, include_model_tags=False)
            if not rendered["eligibleForTraining"]:
                continue
            captions = {form: rendered[form]["positive"].rstrip() + "\n" for form in ("noobai", "anima")}
            for form, text in captions.items():
                validate_training_caption(name, text)
                if rendered[form]["source"] != "user" and installed is None and has_verified_model_pair(record):
                    installed = installed_training_models(settings)
                issues = training_problems(record, rendered, form, *(installed or (None, None)))
                if issues:
                    raise GalleryError(f"{name} ({form}): " + "; ".join(issues))
            row.update(id=path.stem, pixelHash=pixel_hash(path), sourceCaption=source_text, captions=captions,
                       captionHashes={form: text_hash(text) for form, text in captions.items()},
                       annotations={key: record.get(key) for key in ("caption", "notes", "personalTags", "userEdits")},
                       captionWarnings=rendered["warnings"])
            shots.append(row)
        if selected is not None and matched != selected:
            raise GalleryError("Select only accepted images in this completed dataset.")
        if not shots:
            raise GalleryError("No accepted images match the current training rating filter.")
        library.require_review_clear(row["sha256"] for row in shots)
        copy = package / "source.blend"
        report = work / "build.json"
        blender = renderer._blender()
        if blender is None:
            raise GalleryError("Blender was not found on this computer.")
        run_blender(blender, {"operation": "snapshot", "model": str(model), "copy": str(copy),
                              "report": str(report)}, work, on_progress, cancelled)
        if _digest(model) != copy_hash:
            raise GalleryError("The original .blend changed during sealing.")
        inputs = {"source.blend": _digest(copy)}
        if shader:
            shutil.copyfile(shader, package / "toon_style.py")
            inputs["toon_style.py"] = _digest(package / "toon_style.py")
            if inputs["toon_style.py"] != _digest(shader) or stamp(shader) != signature["toon"]:
                raise GalleryError("The Toon script changed during sealing.")
        code = package / "renderer"
        code.mkdir()
        for name in TOOLS:
            shutil.copyfile(renderer.TOOLS / name, code / name)
        hashes = {name: _digest(code / name) for name in TOOLS}
        data = {"format": FORMAT, "blender": read_json(report), "renderer": hashes,
                "inputs": inputs, "sourceBlendHash": copy_hash, "setup": setup, "cape": cape_selection(dataset, setup),
                "captionOptions": options, "captionRules": rules, "shots": shots}
        write_json(package / ARCHIVE, data)
        trust_code = library.directory / "sealed-renderers"
        trust_code.mkdir(exist_ok=True)
        (trust_code / renderer_id(hashes)).touch()
        if shader:
            trust = trusted_shader_receipts(library)
            trust.mkdir(exist_ok=True)
            (trust / inputs["toon_style.py"]).touch()
        if cancelled.is_set():
            raise renderer.RenderCancelled()
        package.rename(archive)
    return {"operation": "seal", "archive": str(archive), "count": len(shots)}


def restore(library, payload, *, on_progress, cancelled):
    archive = absolute(payload.get("archiveFolder"), "archive folder")
    output = destination(payload, archive, "outputFolder")
    data = read_json(archive / ARCHIVE)
    tool_names = set(data["renderer"])
    if data["format"] != FORMAT or tool_names not in (set(LEGACY_TOOLS), set(TOOLS)):
        raise GalleryError("This Silverbench archive format is not supported.")
    hashes = data["renderer"]
    frozen = not matches_installed_renderer(archive, hashes)
    if frozen and not (library.directory / "sealed-renderers" / renderer_id(hashes)).is_file():
        raise GalleryError("Use the matching Silverbench renderer version for this archive.")
    shader_hash = data["inputs"].get("toon_style.py")
    model = archive / "source.blend"
    if _digest(model) != data["inputs"]["source.blend"]:
        raise GalleryError("The archived Blender file failed its checksum.")
    shader = archive / "toon_style.py" if data["setup"]["toon"] else None
    if shader:
        if not shader_hash or _digest(shader) != shader_hash:
            raise GalleryError("The archived Toon script failed its checksum.")
        configured = renderer._toon_module()
        if (not (trusted_shader_receipts(library) / shader_hash).is_file()
                and (configured is None or _digest(configured) != shader_hash)):
            raise GalleryError("This archive uses an unknown Toon script. Configure the matching trusted local Toon script.")
    blender = renderer._blender()
    if blender is None:
        raise GalleryError("Blender was not found on this computer.")
    shots = data["shots"]
    if not shots or len({local_name(row["file"], ".png").casefold() for row in shots}) != len(shots):
        raise GalleryError("The archive is empty or contains duplicate image filenames.")
    for row in shots:
        if row["id"] != Path(row["file"]).stem:
            raise GalleryError(f"The shot ID and the filename disagree: {row['file']}")
        for form in ("noobai", "anima"):
            validate_training_caption(row["file"], row["captions"][form])
            if text_hash(row["captions"][form]) != row["captionHashes"][form]:
                raise GalleryError(f"{form} caption checksum failed: {row['file']}")
    with TemporaryDirectory(dir=output.parent, prefix=".restore-") as temporary:
        work = Path(temporary)
        result = work / "dataset"
        result.mkdir()
        images = work / "frames"
        images.mkdir()
        tools = renderer.TOOLS
        if frozen:
            tools = work / "renderer"
            tools.mkdir()
            for name, digest in hashes.items():
                path = tools / name
                shutil.copyfile(archive / "renderer" / name, path)
                if _digest(path) != digest:
                    raise GalleryError(f"The archived renderer script failed its checksum: {name}")
        run_blender(blender, {"operation": "replay", "model": str(model), "output": str(images),
                              "blender": data["blender"], "setup": data["setup"], "cape": data["cape"],
                              "toonModule": str(shader) if shader else None, "shots": shots},
                    work, on_progress, cancelled, tools=tools)
        actual = read_json(images / "rendered.json")
        verified, mismatches = [], []
        for row in shots:
            if cancelled.is_set():
                raise renderer.RenderCancelled()
            name, expected = row["file"], row["shot"]
            observed = actual[name]
            errors = []
            if pixel_hash(images / name) != row["pixelHash"]:
                errors.append("RGBA pixels changed")
            if observed["expression"] != expected["expression"]:
                errors.append("Expression source changed")
            if "expressionState" in expected and observed["expressionState"] != expected["expressionState"]:
                errors.append("Expression weights changed")
            if observed["renderedParts"] != expected["rendered_parts"]:
                errors.append("Part visibility changed")
            for key in ("part_states", "part_tags", "part_excluded_tags"):
                if key in expected and observed.get(key) != expected[key]:
                    errors.append(f"AegisForge receipt field changed: {key}")
            if errors:
                mismatches.append({"shot": name, "reasons": errors})
            else:
                verified.append({"id": row["id"], "pixelHash": row["pixelHash"],
                                 "captionHashes": row["captionHashes"], **observed})
        if mismatches:
            return {"operation": "restore", "verified": False, "count": len(verified), "mismatches": mismatches}
        for form in ("noobai", "anima"):
            folder = result / form
            folder.mkdir()
            for row in shots:
                name = row["file"]
                shutil.copyfile(images / name, folder / name)
                (folder / Path(name).with_suffix(".txt")).write_bytes(row["captions"][form].encode("utf-8"))
        write_json(result / "verification.json",
                   {"archive": str(archive), "archiveHash": _digest(archive / ARCHIVE),
                    "shots": verified, "verified": True})
        if cancelled.is_set():
            raise renderer.RenderCancelled()
        library.require_review_clear(row["sha256"] for row in shots if "sha256" in row)
        result.rename(output)
    return {"operation": "restore", "archive": str(archive), "output": str(output),
            "count": len(verified), "verified": True, "mismatches": []}


def start(library, payload):
    operation = payload.get("operation")
    if operation not in ("seal", "restore"):
        raise GalleryError("Choose seal or restore.")

    def worker(library, request, *, on_progress, cancelled):
        if not renderer._RENDER_LOCK.acquire(blocking=False):
            raise GalleryError("A character render or archive job is already running.")
        try:
            action = seal if operation == "seal" else restore
            return action(library, request, on_progress=on_progress, cancelled=cancelled)
        finally:
            renderer._RENDER_LOCK.release()

    return renderer.start_job(library, payload, worker=worker)
