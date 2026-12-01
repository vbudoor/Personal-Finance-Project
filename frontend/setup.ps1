$nodeDirectory = "C:\Program Files\nodejs"
if (-not (Test-Path $nodeDirectory)) {
    throw "Node.js was not found at $nodeDirectory. Install it with: winget install --id OpenJS.NodeJS.LTS --exact"
}

$environmentPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($environmentPath -notlike "*$nodeDirectory*") {
    [Environment]::SetEnvironmentVariable(
        "Path",
        "$nodeDirectory;$environmentPath",
        "User"
    )
}

$env:Path = "$nodeDirectory;$env:Path"
& "$nodeDirectory\npm.cmd" install
