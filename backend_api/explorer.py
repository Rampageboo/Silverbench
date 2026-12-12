"""Reveal existing local assets without invoking their file associations."""
import sys
import threading
from collections import deque
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

router = APIRouter()
_export_folders: deque[Path] = deque(maxlen=64)
_guard = threading.Lock()


def remember_export(folder: str) -> None:
    """A successful gallery export may have used the Tauri picker instead of the backend picker."""
    with _guard:
        _export_folders.append(Path(folder))


class RevealRequest(BaseModel):
    path: str | None = None
    galleryId: str | None = None
    control: str | None = None
    reference: str | None = None
    rootId: str | None = None
    modelId: str | None = None
    modelRootId: str | None = None
    render: tuple[str, str, str] | None = None


def _registered_path(request: RevealRequest) -> Path:
    from backend_api.main import service
    from backend_api.gallery import get_library

    if request.modelId:
        from backend_api.model_library import model_path
        return model_path(request.modelId)
    if request.modelRootId:
        from backend_api.model_library import model_root_path
        return model_root_path(request.modelRootId)
    if request.galleryId:
        library = get_library()
        if request.control:
            return library.control_file(request.galleryId, request.control)
        if request.reference:
            from backend_api.gallery import _comfyui
            from backend.gallery_workflow import reference_image
            record = library.asset(request.galleryId)
            source = reference_image(record.get("metadata") or {}, _comfyui(library), request.reference)
            if source is None:
                raise FileNotFoundError()
            return source
        return library.source_path(request.galleryId, root_id=request.rootId or None)
    if request.render:
        from backend.gallery_character_render import image_path
        return image_path(get_library(), *request.render)
    if request.rootId:
        root = next((root for root in get_library().roots() if root["id"] == request.rootId), None)
        if not root:
            raise KeyError(request.rootId)
        return Path(root["path"])
    if not request.path or not Path(request.path).is_absolute():
        raise ValueError("请选择资源文件或文件夹。")
    try:
        return service.path_access.require_path(request.path)
    except PermissionError:
        # Gallery settings and NAS workspaces survive a restart. Only their recorded
        # resources are eligible here, without granting access to sibling paths.
        path = Path(request.path)
        from backend.mocap.engine import engine_exe, python_exe
        if path in (engine_exe(), python_exe().parent.parent):
            return path
        with _guard:
            exports = tuple(_export_folders)
        if any(path == folder or folder in path.parents for folder in exports):
            actual = path.resolve(strict=True)
            if any(actual == folder or folder in actual.parents for folder in exports):
                return actual
        settings = get_library().get_settings()
        for field in ("wdModelPath", "wdTagsPath", "pixaiV10Directory", "captionModelPath", "comfyuiPath"):
            saved = settings.get(field)
            if isinstance(saved, str) and saved and path == Path(saved):
                return path
        from backend.gallery_lora_workspace import inspect_workspace
        for folder in settings.get("loraWorkspaces") or []:
            if not isinstance(folder, str):
                continue
            if path == Path(folder):
                return path
            if Path(folder) not in path.parents and path.suffix.lower() != ".blend":
                continue
            try:
                info = inspect_workspace(folder)
            except (OSError, ValueError):
                continue
            paths = info["resolved"]
            if path == Path(info["document"]["character"]["blend"]) or path in {
                Path(p) for p in (paths["render"], paths["archive"], *paths["datasets"].values(), *paths["loras"].values(),
                                  *(Path(directory) / "dataset.local.toml" for directory in paths["loras"].values()))
            }:
                return path
        raise


def reveal_in_explorer(path: Path) -> None:
    if sys.platform != "win32":
        raise OSError("在 Windows 桌面版中才能使用文件资源管理器。")
    if path.is_dir():
        from backend_api.dialogs import open_directory
        open_directory(path)
        return
    # With cidl=0, the Shell selects the item identified by the absolute PIDL.
    # No command-line quoting, shell parsing or file execution is involved.
    import ctypes as ct
    shell = ct.WinDLL("shell32")
    ole = ct.WinDLL("ole32")
    ole.CoInitializeEx.argtypes = [ct.c_void_p, ct.c_uint]
    ole.CoTaskMemFree.argtypes = [ct.c_void_p]
    ole.CoTaskMemFree.restype = None
    ole.CoUninitialize.restype = None
    shell.SHParseDisplayName.argtypes = [ct.c_wchar_p, ct.c_void_p, ct.POINTER(ct.c_void_p), ct.c_ulong, ct.c_void_p]
    shell.SHOpenFolderAndSelectItems.argtypes = [ct.c_void_p, ct.c_uint, ct.c_void_p, ct.c_ulong]
    pidl = ct.c_void_p()
    hr = ole.CoInitializeEx(None, 2)
    if hr < 0 and hr != -2147417850:  # RPC_E_CHANGED_MODE means COM is already initialized.
        raise OSError(f"COM initialization failed (0x{hr & 0xffffffff:08X})")
    try:
        result = shell.SHParseDisplayName(str(path), None, ct.byref(pidl), 0, None)
        if result >= 0 and pidl:
            result = shell.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
        if result < 0 or not pidl:
            raise OSError(f"Explorer could not select this file (0x{result & 0xffffffff:08X})")
    finally:
        if pidl:
            ole.CoTaskMemFree(pidl)
        if hr >= 0:
            ole.CoUninitialize()


@router.post("/api/explorer/reveal")
def reveal(request: RevealRequest):
    try:
        path = _registered_path(request)
        if not path.is_file() and not path.is_dir():
            raise FileNotFoundError()
        reveal_in_explorer(path)
        return {"ok": True}
    except PermissionError as error:
        raise HTTPException(403, "请从工作台重新选择该文件或目录。") from error
    except (FileNotFoundError, KeyError) as error:
        raise HTTPException(404, "资源已移动或离线，请重新连接目录并刷新。") from error
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    except OSError as error:
        raise HTTPException(500, str(error)) from error
