param(
    [Parameter(Position = 0, Mandatory = $true)]
    [ValidateSet("install", "uninstall", "start", "stop", "status", "logs", "dry-run", "run-once", "daemon")]
    [string]$Command,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ExtraArgs
)

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PyScript = Join-Path $ScriptDir "versus_watcher.py"
& python $PyScript $Command @ExtraArgs
exit $LASTEXITCODE
