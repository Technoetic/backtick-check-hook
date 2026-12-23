# Say at session start that the installed hook cannot run. Python itself cannot report this.
param([string]$PythonPath, [string]$Runtime)
try {
    if (-not ([IO.File]::Exists($PythonPath) -and [IO.File]::Exists((Join-Path $PSScriptRoot $Runtime)))) {
        # Copy the prepared UTF-8 bytes, so that the console code page cannot change them.
        $notice = [IO.File]::ReadAllBytes((Join-Path (Split-Path $PSScriptRoot) 'session_notice.txt'))
        $stdout = [Console]::OpenStandardOutput()
        $stdout.Write($notice, 0, $notice.Length)
        $stdout.Flush()
    }
} catch {
    # A notice never fails a session.
}
exit 0
