# Say at session start that the installed hook cannot run. Python itself cannot report this.
param([string]$PythonPath, [Parameter(ValueFromRemainingArguments)][string[]]$Scripts)
try {
    $needed = @($PythonPath) + @($Scripts | ForEach-Object { Join-Path $PSScriptRoot $_ })
    if ($needed | Where-Object { -not [IO.File]::Exists($_) }) {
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
