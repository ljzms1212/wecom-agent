# 企业微信 Windows 入口：Python 内部校验缓存，失效时扫描，密钥不进入命令行。
param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest)
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$venvPython = Join-Path $here '..\..\.venv\Scripts\python.exe'
$python = if (Test-Path -LiteralPath $venvPython) { $venvPython } else { 'python' }
$env:PYTHONUTF8 = '1'

# 从仓库根目录启动模块，CLI 与 MCP 使用相同的密钥缓存模块。
Push-Location (Join-Path $here '..\..')
try {
    & $python -X utf8 -m decrypt.windows.wecom_win @Rest
    $resultCode = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $resultCode
