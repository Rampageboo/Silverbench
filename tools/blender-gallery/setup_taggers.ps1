param(
    [Parameter(Mandatory)]
    [string] $ModelsDirectory,
    [Parameter(Mandatory)]
    [string] $SampleImage,
    [string] $Python,
    [switch] $DownloadPixAIv10
)

$ErrorActionPreference = 'Stop'
$bundled = Join-Path $PSScriptRoot '../../../python/python.exe'
$installed = Test-Path -LiteralPath $bundled -PathType Leaf
if (-not $Python) {
    $Python = if ($installed) { $bundled } else { 'python' }
}
$taggerRoot = (Resolve-Path -LiteralPath $ModelsDirectory).ProviderPath
$sample = (Resolve-Path -LiteralPath $SampleImage).ProviderPath
foreach ($file in @(
    'wd-eva02-large-tagger-v3/model.onnx',
    'wd-eva02-large-tagger-v3/selected_tags.csv'
)) {
    if (-not (Test-Path -LiteralPath (Join-Path $taggerRoot $file) -PathType Leaf)) {
        throw "Missing model file: $file"
    }
}

function Invoke-Checked([string] $Executable, [string[]] $Arguments) {
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Executable exited with code $LASTEXITCODE" }
}

$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).ProviderPath
Push-Location -LiteralPath $repo
try {
    $layout = if ($installed) { '1' } else { '0' }
    $runtime = & $Python -X utf8 -c "import sys; from backend.gallery_dataset_tagging import runtime_directory; print(runtime_directory(packaged=bool(int(sys.argv[1]))))" $layout
    if ($LASTEXITCODE -ne 0 -or -not $runtime) { throw "Could not resolve the Silverbench gallery tagger directory." }
    $taggerPython = Join-Path $runtime 'Scripts/python.exe'
    Write-Host "Gallery tagger runtime: $runtime"
    if (-not (Test-Path -LiteralPath $taggerPython -PathType Leaf)) {
        Invoke-Checked $Python @('-m', 'venv', $runtime)
    }
    Invoke-Checked $taggerPython @('-m', 'pip', 'install', '--index-url', 'https://download.pytorch.org/whl/cu128',
        'torch==2.10.0+cu128', 'torchvision==0.25.0+cu128')
    Invoke-Checked $taggerPython @('-m', 'pip', 'install', 'onnxruntime-gpu==1.26.0', 'timm==1.0.22',
        'transformers==4.57.6', 'huggingface-hub==0.36.0', 'tokenizers==0.22.2', 'safetensors==0.7.0')

    # Verify the selected runtime with both models before saving the model path.
    $verify = @'
import sys
import torch
from pathlib import Path
from backend.gallery_dataset_tagging import DatasetTagger, PIXAI_V10_FILES, PIXAI_V10_REVISION, settings_for_dataset
from backend.gallery_inference import PIXAI_V10_MODEL_ID

directory = Path(sys.argv[1])
sample = Path(sys.argv[2])
wd = directory / "wd-eva02-large-tagger-v3"
pixai_v10 = directory / "pixai-tagger-v1.0"
if sys.argv[3] == "download":
    from huggingface_hub import snapshot_download

    snapshot_download(PIXAI_V10_MODEL_ID, revision=PIXAI_V10_REVISION, local_dir=pixai_v10,
                      allow_patterns=list(PIXAI_V10_FILES), token=False)
missing = [name for name in PIXAI_V10_FILES if not (pixai_v10/name).is_file()]
if missing:
    raise FileNotFoundError(f"Missing PixAI v1.0 files in {pixai_v10}: {', '.join(missing)}; use -DownloadPixAIv10")
config = settings_for_dataset({})
config.update(wdModelPath=str(wd/"model.onnx"), wdTagsPath=str(wd/"selected_tags.csv"),
              pixaiV10Directory=str(pixai_v10))
print(torch.cuda.get_device_name(0), flush=True)
for adapter, expected in (("wd_onnx", 10861), ("pixai_v10", 30877)):
    tagger = DatasetTagger(adapter, config, python=sys.executable)
    try:
        tagger.reply(lambda: True)
        result = tagger.predict(sample, lambda: True)
        if not result["runtimeVerified"] or len(result["tags"]) != expected:
            raise RuntimeError(f"Unexpected provider or label count for {adapter}")
        print(result["modelId"], result["provider"], len(result["tags"]), flush=True)
    finally:
        tagger.close()
'@
    $action = if ($DownloadPixAIv10) { 'download' } else { 'verify' }
    $verify | & $taggerPython - $taggerRoot $sample $action
    if ($LASTEXITCODE -ne 0) { throw "Two-model GPU verification failed (exit $LASTEXITCODE)." }
    Set-Content -LiteralPath (Join-Path $runtime 'models-root.txt') -Value $taggerRoot -Encoding UTF8
} finally {
    Pop-Location
}
