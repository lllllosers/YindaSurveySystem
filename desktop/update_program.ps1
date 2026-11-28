
param([string]$TargetDir = "")

$ErrorActionPreference = "Stop"
$SourceVersion = '@SOURCE_VERSION@'
$TargetVersion = '@TARGET_VERSION@'
$PackageKind = '@PACKAGE_KIND@'
$ExpectedCommit = '@TARGET_COMMIT@'
$ExpectedExe = '@TARGET_EXE_SHA256@'
$ManifestName = '@MANIFEST_NAME@'
$ExpectedManifest = '@MANIFEST_SHA256@'
$RequiredPackageFiles = @(@REQUIRED_FILES@)
$VersionPair = "V{0}_to_V{1}" -f $SourceVersion, $TargetVersion
$PackageRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$PayloadDir = Join-Path $PackageRoot "update_payload"
$ManifestPath = Join-Path $PayloadDir $ManifestName
$ProgramEntries = @(@PROGRAM_ENTRIES@)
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
    if ((Get-FileHash -LiteralPath $ManifestPath -Algorithm SHA256).Hash -ne $ExpectedManifest) {
        throw "升级包清单与原始完整包不一致。"
    }
    $manifest = @{}
    foreach ($line in Get-Content -LiteralPath $ManifestPath -Encoding UTF8) {
        $parts = $line -split "\x09", 2
        if ($parts.Count -ne 2 -or $parts[0] -cnotmatch '^[a-f0-9]{64}$') {
            throw "升级包校验清单格式无效。"
        }
        $relative = $parts[1]
        $components = $relative -split '/'
        if (@($components | Where-Object { $_ -eq "" -or $_ -in @(".", "..") -or $_ -match '[. ]$|[\x00-\x1f\\:*?"<>|]' }).Count -gt 0) {
            throw ("升级包路径非法：" + $relative)
        }
        $manifest.Add($relative, $parts[0])
    }
    $manifest.Add($ManifestName, $ExpectedManifest)
    foreach ($required in $RequiredPackageFiles) {
        if (-not $manifest.ContainsKey($required)) { throw ("升级包缺少必要文件：" + $required) }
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

function Get-InstallIdentity {
    param([string]$Directory)
    Assert-NoLinks $Directory
    $exe = Join-Path $Directory "YindaSurveySystem.exe"
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
        throw "所选目录不是有效的引大调查系统安装目录。"
    }
    Assert-NoLinks $exe
    $currentVersion = Get-ReleaseValue $Directory "Version"
    if ($currentVersion -cne "V$SourceVersion") {
        throw "本升级包仅支持 V$SourceVersion -> V$TargetVersion。当前目录识别版本：$currentVersion"
    }
    $exeHash = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash
    $declaredHash = Get-ReleaseValue $Directory "ExecutableSHA256"
    if ($null -ne $declaredHash -and $declaredHash -ne $exeHash) {
        throw "现有安装的 EXE 与其发布身份不一致。"
    }
    $info = Join-Path $Directory "RELEASE_INFO.txt"
    $infoHash = (Get-FileHash -LiteralPath $info -Algorithm SHA256).Hash
    return "$currentVersion|$infoHash|$exeHash"
}

function Get-DataSnapshot {
    param([string]$Root)
    if (-not (Test-Path -LiteralPath $Root -PathType Container)) {
        throw "local_data 不是目录或已消失，升级已停止。"
    }
    $tree = Get-Tree $Root $false
    $snapshot = @{}
    foreach ($name in $tree.Keys) {
        $item = $tree[$name]
        $snapshot.Add($name, $(if ($item.PSIsContainer) { "directory" } else {
            (Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256).Hash
        }))
    }
    return $snapshot
}

function Assert-DataSnapshot {
    param([hashtable]$Before, [hashtable]$After, [string]$Label)
    if ($Before.Count -ne $After.Count) {
        throw "$Label 文件集合变化，升级已停止。"
    }
    foreach ($name in $Before.Keys) {
        if (-not $After.ContainsKey($name) -or $Before[$name] -ne $After[$name]) {
            throw ("$Label 内容变化，升级已停止：" + $name)
        }
    }
}

function Backup-Data {
    param([string]$Source, [string]$Backup)
    Assert-ProgramStopped
    $hadData = Test-Path -LiteralPath $Source
    if ($hadData) {
        $before = Get-DataSnapshot $Source
        Copy-Item -LiteralPath $Source -Destination $Backup -Recurse -Force
        Assert-DataSnapshot $before (Get-DataSnapshot $Backup) "local_data 备份"
        Assert-DataSnapshot $before (Get-DataSnapshot $Source) "local_data 源目录"
    }
    elseif (Test-Path -LiteralPath $Source) {
        throw "local_data 在备份期间出现，升级已停止。"
    }
    Assert-ProgramStopped
}

function Restore-ProgramFiles {
    param($InstallDir, $RollbackDir, $MovedNames, $AttemptedNames)
    Write-Host "正在回滚程序文件..." -ForegroundColor Yellow
    $failed = @()
    foreach ($name in $AttemptedNames) {
        try {
            $destination = Join-Path $InstallDir $name
            if (Test-Path -LiteralPath $destination) {
                Assert-NoLinks $destination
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
    Write-Host "升级期间请勿启动 Desktop。升级锁只协调升级器，不能阻止旧版 Desktop 启动。"
    $manifest = Read-PayloadManifest
    Assert-ProgramStopped
    if ([string]::IsNullOrWhiteSpace($TargetDir)) { $TargetDir = Select-InstallDirectory }
    $TargetDir = [IO.Path]::GetFullPath($TargetDir).TrimEnd([char]'\')
    if (
        $TargetDir -eq $PackageRoot -or
        $TargetDir.StartsWith($PackageRoot + '\', [StringComparison]::OrdinalIgnoreCase) -or
        $PackageRoot.StartsWith($TargetDir + '\', [StringComparison]::OrdinalIgnoreCase)
    ) { throw "请将升级包解压到安装目录之外的独立文件夹。" }
    $installIdentity = Get-InstallIdentity $TargetDir
    $Lock = New-Object System.IO.FileStream(
        (Join-Path $TargetDir ".yinda-update.lock"), [IO.FileMode]::CreateNew,
        [IO.FileAccess]::ReadWrite, [IO.FileShare]::None, 4096, [IO.FileOptions]::DeleteOnClose
    )
    if ((Get-InstallIdentity $TargetDir) -cne $installIdentity) {
        throw "取得升级锁后发现目标安装身份变化，升级已停止。"
    }
    Assert-ProgramStopped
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
    Write-Step "备份并校验 local_data"
    Backup-Data $localData $dataBackup
    if ((Get-InstallIdentity $TargetDir) -cne $installIdentity) {
        throw "备份期间目标安装身份变化，升级已停止。"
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
        ) | Set-Content -LiteralPath (Join-Path $backupRoot "UPDATE_COMPLETED.pending") -Encoding UTF8
        Move-Item -LiteralPath (Join-Path $backupRoot "UPDATE_COMPLETED.pending") -Destination (Join-Path $backupRoot "UPDATE_COMPLETED.txt")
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
