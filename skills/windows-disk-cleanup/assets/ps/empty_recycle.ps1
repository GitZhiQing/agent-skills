param(
    [Parameter(Mandatory = $true)]
    [string]$DriveRoot,
    [Parameter(Mandatory = $true)]
    [string]$ConfirmText
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding

try {
    $root = [System.IO.Path]::GetPathRoot((Resolve-Path -LiteralPath $DriveRoot).Path)
    if ($root -notmatch '^[A-Za-z]:\\$') {
        throw 'only local drive roots are supported'
    }
    $expected = $root.TrimEnd('\')
    if ($ConfirmText.TrimEnd('\') -ine $expected) {
        throw 'confirmation text does not match the target drive'
    }
    $before = (Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$($root.TrimEnd('\'))'").FreeSpace
    Clear-RecycleBin -DriveLetter $root.Substring(0, 1) -Force -ErrorAction Stop
    $after = (Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$($root.TrimEnd('\'))'").FreeSpace
    [pscustomobject]@{
        ok = $true
        drive = $root
        freed = [int64]$after - [int64]$before
    } | ConvertTo-Json -Compress
    exit 0
}
catch {
    [pscustomobject]@{ ok = $false; drive = $DriveRoot; error = $_.Exception.Message } | ConvertTo-Json -Compress
    exit 1
}
