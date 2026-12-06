param(
    [Parameter(Mandatory)]
    [string] $ModelsDirectory,
    [Parameter(Mandatory)]
    [string] $SampleImage,
    [string] $Python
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
    'wd-eva02-large-tagger-v3/selected_tags.csv',
    'pixai-tagger-v0.9/model_v0.9.pth',
    'pixai-tagger-v0.9/tags_v0.9_13k.json'
)) {
    if (-not (Test-Path -LiteralPath (Join-Path $taggerRoot $file) -PathType Leaf)) {
        throw "Missing model file: $file"
    }
}

$data = if ($env:RWB_APP_DATA) {
    $env:RWB_APP_DATA
} elseif ($installed) {
    Join-Path $env:LOCALAPPDATA 'RampageWorkbench'
} else {
    Join-Path $env:APPDATA 'RampageWorkbench'
}
$runtime = Join-Path $data 'runtime/gallery-taggers'
$taggerPython = Join-Path $runtime 'Scripts/python.exe'
function Invoke-Checked([string] $Executable, [string[]] $Arguments) {
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Executable exited with code $LASTEXITCODE" }
}

if (-not (Test-Path -LiteralPath $taggerPython -PathType Leaf)) {
    Invoke-Checked $Python @('-m', 'venv', $runtime)
}
Invoke-Checked $taggerPython @('-m', 'pip', 'install', '--index-url', 'https://download.pytorch.org/whl/cu128',
    'torch==2.10.0+cu128', 'torchvision==0.25.0+cu128')
Invoke-Checked $taggerPython @('-m', 'pip', 'install', 'onnxruntime-gpu==1.26.0', 'timm==1.0.22')

# Require real inference with both local checkpoints before recording the NAS path.
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).ProviderPath
Push-Location -LiteralPath $repo
try {
    $verify = @'
import sys
import torch
from pathlib import Path
from backend.gallery_dataset_tagging import DatasetTagger, settings_for_dataset

directory = Path(sys.argv[1])
sample = Path(sys.argv[2])
wd = directory / "wd-eva02-large-tagger-v3"
config = settings_for_dataset({})
config.update(wdModelPath=str(wd/"model.onnx"), wdTagsPath=str(wd/"selected_tags.csv"),
              pixaiModelPath=str(directory/"pixai-tagger-v0.9"/"model_v0.9.pth"))
print(torch.cuda.get_device_name(0), flush=True)
for adapter in ("wd_onnx", "pixai"):
    tagger = DatasetTagger(adapter, config)
    try:
        tagger.reply(lambda: True)
        result = tagger.predict(sample, lambda: True)
        print(result["modelId"], result["provider"], len(result["tags"]), flush=True)
    finally:
        tagger.close()
'@
    $verify | & $taggerPython - $taggerRoot $sample
    if ($LASTEXITCODE -ne 0) { throw "Dual-tagger GPU verification failed (exit $LASTEXITCODE)." }
    Set-Content -LiteralPath (Join-Path $runtime 'models-root.txt') -Value $taggerRoot -Encoding UTF8
} finally {
    Pop-Location
}
