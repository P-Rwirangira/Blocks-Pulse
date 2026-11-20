param(
    [Parameter(Mandatory = $true)]
    [string]$Message,

    [Parameter(Mandatory = $false, ValueFromRemainingArguments = $true)]
    [string[]]$Path,

    [Parameter(Mandatory = $false)]
    [ValidateSet(0, 1)]
    [int]$DayOffset = 1
)

$ErrorActionPreference = "Stop"

$latestIso = git log -1 --format=%aI
if ([string]::IsNullOrWhiteSpace($latestIso)) {
    throw "No previous commit exists. Create the initial commit first."
}

$latest = [DateTimeOffset]::Parse($latestIso)
$now = [DateTimeOffset]::Now
$nextDate = $latest.Date.AddDays($DayOffset)
$randomHour = Get-Random -Minimum 0 -Maximum 24
$randomMinute = Get-Random -Minimum 0 -Maximum 60
$randomSecond = Get-Random -Minimum 0 -Maximum 60
$candidate = [DateTimeOffset]::new($nextDate.Year, $nextDate.Month, $nextDate.Day, $randomHour, $randomMinute, $randomSecond, $latest.Offset)
$candidate = if ($DayOffset -eq 0 -and $candidate -le $latest) {
    $latest.AddSeconds((Get-Random -Minimum 1 -Maximum 3601))
} else {
    $candidate
}
$next = if ($candidate -gt $now) { $now } else { $candidate }
$nextIso = $next.ToString("yyyy-MM-dd'T'HH:mm:sszzz")

if ($Path -and $Path.Count -gt 0) {
    git add -- $Path
}

if (-not (git diff --cached --quiet)) {
    $env:GIT_AUTHOR_DATE = $nextIso
    $env:GIT_COMMITTER_DATE = $nextIso
    git commit -m $Message
    Remove-Item Env:GIT_AUTHOR_DATE
    Remove-Item Env:GIT_COMMITTER_DATE
} else {
    throw "No staged changes found. Supply paths or stage changes before running this command."
}
