# Windows 端到端测试入口：共用账号密钥缓存，不打印或传递密钥。
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$venvPython = Join-Path $here '..\..\.venv\Scripts\python.exe'
$python = if (Test-Path -LiteralPath $venvPython) { $venvPython } else { 'python' }
$env:PYTHONUTF8 = '1'
$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm'
# 模块启动需要仓库根目录；测试本身可能导出聊天，不能用作仅校验缓存的检查。
Push-Location (Join-Path $here '..\..')
try {
    & $python -X utf8 -m decrypt.windows.run_test_impl "$stamp"
    $resultCode = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $resultCode
