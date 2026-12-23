# Run the Codex adapter with an interpreter whose path cmd and PowerShell would quote differently.
# install.py registers this file as: -Installed -PythonPath PATH
param([string]$PythonPath, [switch]$Installed)

$ErrorActionPreference = 'Stop'
try {
    if ([IO.Path]::IsPathRooted($PythonPath)) {
        & $PythonPath -I -S -X utf8 -B (Join-Path $PSScriptRoot 'hook_runtime.py')
    }
} catch {
    # The contract allows a command on errors. The adapter itself writes every denial.
}
exit 0
