
param([string]$TargetDir = "")

$ErrorActionPreference = "Stop"
$SourceVersion = '@SOURCE_VERSION@'
$TargetVersion = '@TARGET_VERSION@'
$PackageKind = '@PACKAGE_KIND@'
$ExpectedCommit = '@TARGET_COMMIT@'
$ExpectedExe = '@TARGET_EXE_SHA256@'
$VersionPair = "V{0}_to_V{1}" -f $SourceVersion, $TargetVersion
$PackageRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PayloadDir = Join-Path $PackageRoot "update_payload"
$ManifestPath = Join-Path $PackageRoot "UPDATE_MANIFEST.sha256"
$ProgramEntries = @("YindaSurveySystem.exe", "RELEASE_INFO.txt", "_internal", "templates", "README.md", "RELEASE_NOTES.md")
$RuntimeNames = @("local_data", "data", "backup", "backups", "upgrade_backups", "storage")
$Lock = $null

function Write-Step {
    param([string]$Message)
    Write-Host ""
    Write-Host ("[V$TargetVersion] " + $Message) -ForegroundColor Cyan
}

function Get-ReleaseValue {
    param([string]$Directory, [string]$Key)
    $file = Join-Path $Directory "RELEASE_INFO.txt"
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { return $null }
    Assert-NoLinks $file
    $matchesForKey = @(Select-String -LiteralPath $file -Encoding UTF8 -Pattern ('^' + $Key + '=(.*)$'))
    if ($matchesForKey.Count -ne 1) { return $null }
    return $matchesForKey[0].Matches[0].Groups[1].Value
}

function Assert-NoLinks {
    param([string]$Path)
    $item = Get-Item -LiteralPath $Path -Force
    while ($null -ne $item) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw ("目录或文件包含链接：" + $item.FullName)
        }
        $item = if ($item -is [IO.DirectoryInfo]) { $item.Parent } else { $item.Directory }
    }
}

function Get-Tree {
    param([string]$Root, [bool]$IsProgram)
    Assert-NoLinks $Root
    $tree = @{}
    $directories = New-Object System.Collections.Stack
    $directories.Push($Root)
    while ($directories.Count -gt 0) {
        foreach ($item in Get-ChildItem -LiteralPath ($directories.Pop()) -Force) {
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw ("目录或文件包含链接：" + $item.FullName)
            }
            $name = $item.Name
            if ($IsProgram -and ($name -in $RuntimeNames -or $name -match '(^\.env|[. ]$|[\x00-\x1f\\:*?"<>|]|^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(\.|$)|\.(db|sqlite3?)(-(wal|shm|journal))?$|\.(ydtask|ydresult|dump)$)')) {
                throw ("升级包路径非法或包含运行数据：" + $item.FullName)
            }
            $relative = $item.FullName.Substring($Root.Length + 1).Replace('\', '/')
            $tree.Add($relative, $item)
            if ($item.PSIsContainer) { $directories.Push($item.FullName) }
        }
    }
    return $tree
}

function Assert-PayloadFiles {
    param([string]$Root, [hashtable]$Manifest, [bool]$PayloadOnly)
    if ($PayloadOnly) {
        foreach ($item in Get-ChildItem -LiteralPath $Root -Force) {
            if ($item.Name -notin $ProgramEntries) {
                throw ("升级包包含非法顶层文件：" + $item.Name)
            }
        }
        $tree = Get-Tree $Root $true
        $actualFiles = @($tree.Keys | Where-Object { -not $tree[$_].PSIsContainer })
        if ($actualFiles.Count -ne $Manifest.Count) { throw "升级包存在清单外文件或文件缺失。" }
    }
    foreach ($path in $Manifest.Keys) {
        if ($PayloadOnly -and (-not $tree.ContainsKey($path) -or $tree[$path].PSIsContainer)) {
            throw ("升级包文件缺失或清单别名无效：" + $path)
        }
        $file = Join-Path $Root $path.Replace('/', '\')
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw ("升级包文件缺失：" + $path) }
        $actual = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
        if ($actual -ne $Manifest[$path]) { throw ("升级包文件校验失败：" + $path) }
    }
}

function Read-PayloadManifest {
    Write-Step "校验升级包完整性"
    Assert-NoLinks $ManifestPath
    $manifest = @{}
    foreach ($line in Get-Content -LiteralPath $ManifestPath -Encoding UTF8) {
        $parts = $line -split "\x09", 2
        if ($parts.Count -ne 2 -or $parts[0] -notmatch '^[a-f0-9]{64}$' -or $parts[1] -notmatch '^update_payload/(.+)$') {
            throw "升级包校验清单格式无效。"
        }
        $relative = $Matches[1]
        $components = $relative -split '/'
        if (@($components | Where-Object { $_ -eq "" -or $_ -in @(".", "..") -or $_ -match '[. ]$|[\x00-\x1f\\:*?"<>|]' }).Count -gt 0) {
            throw ("升级包路径非法：" + $relative)
        }
        $manifest.Add($relative, $parts[0])
    }
    foreach ($required in @("YindaSurveySystem.exe", "RELEASE_INFO.txt", "README.md", "_internal/sqlite3.dll")) {
        if (-not $manifest.ContainsKey($required)) { throw ("升级包缺少必要文件：" + $required) }
    }
    if (@($manifest.Keys | Where-Object { $_ -like 'templates/excel/*.xlsx' }).Count -eq 0) {
        throw "升级包缺少正式 Excel 模板。"
    }
    Assert-PayloadFiles $PayloadDir $manifest $true
    if (
        (Get-ReleaseValue $PayloadDir "Version") -cne "V$TargetVersion" -or
        (Get-ReleaseValue $PayloadDir "GitCommit") -cne $ExpectedCommit -or
        (Get-ReleaseValue $PayloadDir "ArtifactKind") -cne $PackageKind -or
        (Get-ReleaseValue $PayloadDir "ExecutableSHA256") -ne $ExpectedExe -or
        $manifest["YindaSurveySystem.exe"] -ne $ExpectedExe
    ) { throw "升级包与目标完整程序的身份不一致。" }
    return $manifest
}

function Select-InstallDirectory {
    Add-Type -AssemblyName System.Windows.Forms
    $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
    try {
        $dialog.Description = "请选择当前 V$SourceVersion 程序所在文件夹"
        $dialog.ShowNewFolderButton = $false
        if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) {
            throw "未选择安装目录，升级已取消。"
        }
        return $dialog.SelectedPath
    }
    finally { $dialog.Dispose() }
}

function Assert-ProgramStopped {
    if (Get-Process -Name "YindaSurveySystem" -ErrorAction SilentlyContinue) {
        throw "检测到引大调查系统仍在运行。请完全关闭程序后重新升级。"
    }
}

function Assert-DataBackup {
    param([string]$Source, [string]$Backup)
    $original = Get-Tree $Source $false
    Copy-Item -LiteralPath $Source -Destination $Backup -Recurse -Force
    $copied = Get-Tree $Backup $false
    if ($copied.Count -ne $original.Count) { throw "local_data 备份不完整，升级已停止。" }
    foreach ($name in $original.Keys) {
        if (-not $copied.ContainsKey($name) -or $original[$name].PSIsContainer -ne $copied[$name].PSIsContainer) {
            throw ("local_data 备份缺项：" + $name)
        }
        if (-not $original[$name].PSIsContainer) {
            $hash = (Get-FileHash -LiteralPath $original[$name].FullName -Algorithm SHA256).Hash
            if ($hash -ne (Get-FileHash -LiteralPath $copied[$name].FullName -Algorithm SHA256).Hash) {
                throw ("local_data 备份校验失败：" + $name)
            }
        }
    }
}

function Restore-ProgramFiles {
    param($InstallDir, $RollbackDir, $MovedNames, $AttemptedNames)
    Write-Host "正在回滚程序文件..." -ForegroundColor Yellow
    $failed = @()
    foreach ($name in $AttemptedNames) {
        try {
            $destination = Join-Path $InstallDir $name
            if (Test-Path -LiteralPath $destination) {
                Remove-Item -LiteralPath $destination -Recurse -Force
            }
        }
        catch { $failed += $name }
    }
    for ($index = $MovedNames.Count - 1; $index -ge 0; $index--) {
        $name = $MovedNames[$index]
        try {
            $destination = Join-Path $InstallDir $name
            if (Test-Path -LiteralPath $destination) { throw "回滚位置已存在文件。" }
            Move-Item -LiteralPath (Join-Path $RollbackDir $name) -Destination $destination
        }
        catch { $failed += $name }
    }
    if ($failed.Count) {
        throw ("程序回滚未完成，请保留目录并人工恢复：" + $RollbackDir + "；文件：" + ($failed -join ", "))
    }
}

try {
    Write-Host "引大调查系统 V$SourceVersion -> V$TargetVersion 安全升级程序 ($PackageKind)"
    $manifest = Read-PayloadManifest
    Assert-ProgramStopped
    if ([string]::IsNullOrWhiteSpace($TargetDir)) { $TargetDir = Select-InstallDirectory }
    $TargetDir = [IO.Path]::GetFullPath($TargetDir).TrimEnd([char]'\')
    if (
        $TargetDir -eq $PackageRoot -or
        $TargetDir.StartsWith($PackageRoot + '\', [StringComparison]::OrdinalIgnoreCase) -or
        $PackageRoot.StartsWith($TargetDir + '\', [StringComparison]::OrdinalIgnoreCase)
    ) { throw "请将升级包解压到安装目录之外的独立文件夹。" }
    Assert-NoLinks $TargetDir
    if (-not (Test-Path -LiteralPath (Join-Path $TargetDir "YindaSurveySystem.exe") -PathType Leaf)) {
        throw "所选目录不是有效的引大调查系统安装目录。"
    }
    $currentVersion = Get-ReleaseValue $TargetDir "Version"
    if ($currentVersion -cne "V$SourceVersion") {
        throw "本升级包仅支持 V$SourceVersion -> V$TargetVersion。当前目录识别版本：$currentVersion"
    }
    $Lock = New-Object System.IO.FileStream(
        (Join-Path $TargetDir ".yinda-update.lock"), [IO.FileMode]::CreateNew,
        [IO.FileAccess]::ReadWrite, [IO.FileShare]::None, 4096, [IO.FileOptions]::DeleteOnClose
    )
    $payloadItems = @(Get-ChildItem -LiteralPath $PayloadDir -Force)
    foreach ($item in $payloadItems) {
        $destination = Join-Path $TargetDir $item.Name
        if (Test-Path -LiteralPath $destination) {
            Assert-NoLinks $destination
            if ((Get-Item -LiteralPath $destination -Force).PSIsContainer) { $null = Get-Tree $destination $true }
        }
    }

    $backupParent = Join-Path $TargetDir "upgrade_backups"
    if (-not (Test-Path -LiteralPath $backupParent)) {
        New-Item -ItemType Directory -Path $backupParent | Out-Null
    }
    Assert-NoLinks $backupParent
    $stamp = (Get-Date -Format "yyyyMMdd_HHmmss_fff") + "_" + [Guid]::NewGuid().ToString("N")
    $backupRoot = Join-Path $backupParent ($VersionPair + "_" + $stamp)
    New-Item -ItemType Directory -Path $backupRoot | Out-Null
    $localData = Join-Path $TargetDir "local_data"
    $dataBackup = Join-Path $backupRoot "local_data"
    if (Test-Path -LiteralPath $localData) {
        if (-not (Test-Path -LiteralPath $localData -PathType Container)) { throw "local_data 不是目录，升级已停止。" }
        Write-Step "备份并校验 local_data"
        Assert-DataBackup $localData $dataBackup
    }
    Copy-Item -LiteralPath (Join-Path $TargetDir "RELEASE_INFO.txt") -Destination (Join-Path $backupRoot "RELEASE_INFO_V$SourceVersion.txt")
    $rollbackDir = Join-Path $backupRoot "program_rollback"
    New-Item -ItemType Directory -Path $rollbackDir | Out-Null
    $movedNames = New-Object System.Collections.ArrayList
    $attemptedNames = New-Object System.Collections.ArrayList
    Assert-ProgramStopped

    try {
        Write-Step "替换程序 V$SourceVersion -> V$TargetVersion"
        foreach ($item in $payloadItems) {
            $destination = Join-Path $TargetDir $item.Name
            if (Test-Path -LiteralPath $destination) {
                Move-Item -LiteralPath $destination -Destination $rollbackDir
                [void]$movedNames.Add($item.Name)
            }
        }
        foreach ($item in $payloadItems) {
            $destination = Join-Path $TargetDir $item.Name
            if (Test-Path -LiteralPath $destination) { throw ("程序位置已存在文件：" + $item.Name) }
            [void]$attemptedNames.Add($item.Name)
            Copy-Item -LiteralPath $item.FullName -Destination $destination -Recurse -Force
        }
        Assert-PayloadFiles $TargetDir $manifest $false
        @(
            "YindaSurveySystem V$SourceVersion -> V$TargetVersion ($PackageKind)"
            ("Completed=" + (Get-Date).ToString("s"))
            ("Target=" + $TargetDir)
            ("LocalDataBackup=" + $dataBackup)
            ("GitCommit=" + $ExpectedCommit)
            "程序文件替换已通过校验。首次启动和数据库迁移须按本版本交付说明另行验证。"
        ) | Set-Content -LiteralPath (Join-Path $backupRoot "UPDATE_COMPLETED.txt") -Encoding UTF8
    }
    catch {
        Restore-ProgramFiles $TargetDir $rollbackDir $movedNames $attemptedNames
        throw
    }
    try { Remove-Item -LiteralPath $rollbackDir -Recurse -Force }
    catch { Write-Warning "未能移除旧程序暂存目录，请保留并人工核对：$rollbackDir" }
    Write-Host "V$TargetVersion 程序文件升级完成。备份记录：$backupRoot"
    exit 0
}
catch {
    Write-Host "升级未完成。" -ForegroundColor Red
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
finally {
    if ($null -ne $Lock) { $Lock.Dispose() }
}
