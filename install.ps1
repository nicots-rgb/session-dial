# session-dial installer (Windows, idempotent, safe to rerun).
# - Auto-detects Claude Code, Codex (ChatGPT desktop app), and Antigravity
# - Registers only the apps installed on this PC (backs up every edited config first)
# - Single-PC mode by default; starts the Tailscale peer service when peers.json has
#   peer machines configured or when -WithTailscale is passed.
param(
  [switch]$WithTailscale,
  [switch]$SkipService,
  [string]$HomeDir = $env:USERPROFILE,
  [switch]$SkipClaudeCli
)

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$dial = Join-Path $here 'dial.py'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$results = New-Object System.Collections.Generic.List[string]
$utf8 = New-Object System.Text.UTF8Encoding($false)
$configuredApps = 0

function Add-Result($level, $text) {
  $results.Add(('{0,-5} {1}' -f $level, $text))
}

function Backup-File($path) {
  if ((Test-Path $path) -and (Get-Item $path).Length -gt 0) {
    Copy-Item $path "$path.bak-session-dial-$stamp"
  }
}

function Test-Python311($exePath) {
  if (-not $exePath -or -not (Test-Path $exePath)) { return $false }
  try {
    & $exePath -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" *> $null
    return ($LASTEXITCODE -eq 0)
  } catch {
    return $false
  }
}

function Test-TailscaleMapping($statusText, $port, $localPort) {
  $portRe = ":$port(\b|/|\s|$)"
  $rootBackendRe = "^\|--\s+/\s+proxy\s+https?://(127\.0\.0\.1|localhost):$localPort(\b|/|\s|$)"
  $inBlock = $false
  foreach ($line in ($statusText -split "`r?`n")) {
    $trimmed = $line.Trim()
    if (-not $trimmed) { continue }
    if (-not [char]::IsWhiteSpace($line[0]) -and -not $trimmed.StartsWith('|--')) {
      $inBlock = ($trimmed -match $portRe)
    } elseif ($inBlock -and ($trimmed -match $rootBackendRe)) {
      return $true
    }
  }
  return $false
}

function Test-IsDialCommand($cmdLine) {
  if (-not $cmdLine) { return $false }
  return ($cmdLine -match '(?:^|[\s"''\\/])dial\.py(?=$|[\s"''])')
}

function Test-CommandUsesPath($cmdLine, $expectedPath) {
  if (-not $cmdLine) { return $false }
  return ($cmdLine.IndexOf($expectedPath, [System.StringComparison]::OrdinalIgnoreCase) -ge 0)
}

# 1. Python 3.11+ (stdlib only, no pip packages required)
$py = $null
$pyCandidates = @(
  "$env:LOCALAPPDATA\Programs\Python\Python314\python.exe",
  "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
  "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
  "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
  "$env:ProgramFiles\Python314\python.exe",
  "$env:ProgramFiles\Python313\python.exe",
  "$env:ProgramFiles\Python312\python.exe",
  "$env:ProgramFiles\Python311\python.exe"
)
foreach ($c in $pyCandidates) {
  if (Test-Python311 $c) { $py = $c; break }
}
if (-not $py) {
  $found = Get-Command python -ErrorAction SilentlyContinue
  if ($found -and $found.Source -notmatch 'WindowsApps' -and (Test-Python311 $found.Source)) {
    $py = $found.Source
  }
}
if (-not $py) {
  Write-Host 'Python 3.11 or newer is required. Install it from https://www.python.org/downloads/windows/ and rerun.'
  exit 1
}
$pyw = Join-Path (Split-Path $py) 'pythonw.exe'
Add-Result 'OK' "Python: $py"

# 2. Claude Code
$claude = $null
if (-not $SkipClaudeCli) {
  $claude = Get-ChildItem "$env:LOCALAPPDATA\Claude-Data\*claude_*\claude-code\*\*\claude.exe" -ErrorAction SilentlyContinue |
    Sort-Object { [version]($_.Directory.Parent.Name) } -Descending |
    Select-Object -First 1 -ExpandProperty FullName
  if (-not $claude) {
    $c = Get-Command claude -ErrorAction SilentlyContinue
    if ($c) { $claude = $c.Source }
  }
}
if ($claude) {
  $configuredApps += 1
  try {
    try { & $claude mcp remove session-dial --scope user *> $null } catch { }
    & $claude mcp add --scope user session-dial -- $py $dial mcp --app claude *> $null
    $mcpOk = ($LASTEXITCODE -eq 0)
    Add-Result ($(if ($mcpOk) { 'OK' } else { 'FAIL' })) 'Claude Code: MCP connector registered for all sessions'

    # Refresh the local marketplace cleanly so moving the repo folder works on rerun.
    try { & $claude plugin marketplace remove session-dial-local *> $null } catch { }
    & $claude plugin marketplace add (Join-Path $here 'claude-marketplace') *> $null
    & $claude plugin install session-dial@session-dial-local --scope user *> $null
    $listed = (& $claude plugin list 2>&1 | Out-String) -match 'session-dial@session-dial-local'
    Add-Result ($(if ($listed) { 'OK' } else { 'FAIL' })) 'Claude Code: inbox add-on installed (active in sessions started from now on)'
  } catch {
    Add-Result 'FAIL' "Claude Code: $($_.Exception.Message)"
  }
} else {
  Add-Result 'SKIP' 'Claude Code: not installed on this PC'
}

# 3. Codex (ChatGPT desktop app) - parsed and validated with Python tomllib before writing
$codexDir = Join-Path $HomeDir '.codex'
$toml = Join-Path $codexDir 'config.toml'
if (Test-Path $codexDir) {
  $configuredApps += 1
  try {
    Backup-File $toml
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $codexOut = & $py $dial configure-codex $toml $py $dial 2>&1
    $codexCode = $LASTEXITCODE
    $ErrorActionPreference = $prevEap
    if ($codexCode -ne 0) {
      Add-Result 'FAIL' "Codex: $(($codexOut | Out-String).Trim())"
    } elseif (($codexOut | Out-String).Trim() -eq 'updated') {
      Add-Result 'OK' 'Codex: connector config updated in place and validated (preserved custom settings)'
    } else {
      Add-Result 'OK' 'Codex: connector registered and validated (new threads pick it up)'
    }
  } catch {
    Add-Result 'FAIL' "Codex: $($_.Exception.Message)"
  }
} else {
  Add-Result 'SKIP' 'Codex: ~/.codex not found on this PC'
}

# 4. Antigravity
$agRoot = Join-Path $HomeDir '.gemini\antigravity'
$agConfig = Join-Path $HomeDir '.gemini\config\mcp_config.json'
if (Test-Path $agRoot) {
  $configuredApps += 1
  try {
    New-Item -ItemType Directory -Force (Split-Path $agConfig) | Out-Null
    Backup-File $agConfig
    $raw = if (Test-Path $agConfig) { [IO.File]::ReadAllText($agConfig).Trim() } else { '' }
    $obj = if ($raw) { $raw | ConvertFrom-Json } else { New-Object psobject }
    if (-not $obj.PSObject.Properties['mcpServers']) {
      $obj | Add-Member -NotePropertyName mcpServers -NotePropertyValue (New-Object psobject)
    }
    $entry = [pscustomobject]@{ command = $py; args = @($dial, 'mcp', '--app', 'antigravity') }
    if ($obj.mcpServers.PSObject.Properties['session-dial']) {
      $obj.mcpServers.'session-dial' = $entry
    } else {
      $obj.mcpServers | Add-Member -NotePropertyName 'session-dial' -NotePropertyValue $entry
    }
    [IO.File]::WriteAllText($agConfig, ($obj | ConvertTo-Json -Depth 8), $utf8)
    Add-Result 'OK' 'Antigravity: connector registered (restart Antigravity to load it)'
  } catch {
    Add-Result 'FAIL' "Antigravity: $($_.Exception.Message)"
  }
} else {
  Add-Result 'SKIP' 'Antigravity: not installed on this PC'
}

# 4b. Hermes (optional, Windows native %LOCALAPPDATA%\hermes or ~/.hermes)
$hermesCfg = $null
$hermesCandidates = @(
  (Join-Path $HomeDir 'AppData\Local\hermes\config.yaml'),
  (Join-Path $HomeDir '.hermes\config.yaml')
)
foreach ($hc in $hermesCandidates) {
  if (Test-Path $hc) { $hermesCfg = $hc; break }
}
if ($hermesCfg) {
  $configuredApps += 1
  try {
    Backup-File $hermesCfg
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $hOut = & $py $dial configure-hermes $hermesCfg $py $dial 2>&1
    $hCode = $LASTEXITCODE
    $ErrorActionPreference = $prevEap
    if ($hCode -ne 0) {
      Add-Result 'FAIL' "Hermes: $(($hOut | Out-String).Trim())"
    } elseif (($hOut | Out-String).Trim() -eq 'updated') {
      Add-Result 'OK' 'Hermes: connector config updated in config.yaml (preserved sibling MCP servers)'
    } else {
      Add-Result 'OK' 'Hermes: connector registered in config.yaml (reopen Hermes to load it)'
    }
  } catch {
    Add-Result 'FAIL' "Hermes: $($_.Exception.Message)"
  }
} else {
  Add-Result 'SKIP' 'Hermes: config.yaml not found on this PC'
}

if ($configuredApps -eq 0) {
  Add-Result 'FAIL' 'Apps: none of Claude Code, Codex, Antigravity, or Hermes were found on this PC'
}

# 5. Multi-PC peer service and Tailscale (opt-in)
$peersPath = Join-Path $here 'peers.json'
$port = 47810
$localPort = 47811
$hasPeers = $false
if (Test-Path $peersPath) {
  try {
    $peersCfg = [IO.File]::ReadAllText($peersPath) | ConvertFrom-Json
    if ($peersCfg.port) { $port = [int]$peersCfg.port }
    if ($peersCfg.local_port) { $localPort = [int]$peersCfg.local_port }
    if ($peersCfg.machines) {
      $machineCount = @($peersCfg.machines.PSObject.Properties).Count
      if ($machineCount -ge 2) { $hasPeers = $true }
    }
  } catch {
    Add-Result 'FAIL' "peers.json: invalid JSON ($($_.Exception.Message))"
  }
}

$multiPcMode = (-not $SkipService -and ($WithTailscale -or $hasPeers))
if ($multiPcMode) {
  $serviceOwned = $false
  $needStart = $false
  $portBlocked = $false

  $listeners = @(Get-NetTCPConnection -LocalPort $localPort -State Listen -ErrorAction SilentlyContinue)
  if ($listeners.Count -eq 0) {
    $needStart = $true
  } else {
    $ownerPid = $listeners[0].OwningProcess
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $ownerPid" -ErrorAction SilentlyContinue
    $cmdText = if ($proc) { [string]$proc.CommandLine } else { '' }
    $isDialWorker = ((Test-IsDialCommand $cmdText) -and $cmdText -match '\bserve-worker\b')
    $isDialServe = ((Test-IsDialCommand $cmdText) -and $cmdText -match '\bserve\b')

    if ($isDialWorker -or $isDialServe) {
      if (Test-CommandUsesPath $cmdText $dial) {
        $serviceOwned = $true
      } else {
        # Only stop the exact prior worker and its verified supervisor parent.
        $toStop = New-Object System.Collections.Generic.List[int]
        if ($cmdText -match '--parent\s+(\d+)') {
          $supPid = [int]$Matches[1]
          $supProc = Get-CimInstance Win32_Process -Filter "ProcessId = $supPid" -ErrorAction SilentlyContinue
          if ($supProc -and (Test-IsDialCommand ([string]$supProc.CommandLine)) -and ([string]$supProc.CommandLine -match '\bserve\b')) {
            $toStop.Add($supPid)
          }
        }
        $toStop.Add([int]$ownerPid)
        foreach ($killPid in $toStop) {
          Stop-Process -Id $killPid -Force -ErrorAction SilentlyContinue
        }
        Start-Sleep 2
        $needStart = $true
      }
    } else {
      $portBlocked = $true
      Add-Result 'FAIL' "Peer service: port $localPort is already used by another program (PID $ownerPid). Change local_port in peers.json."
    }
  }

  if ($needStart -and -not $portBlocked) {
    Start-Process $pyw -ArgumentList "`"$dial`"", 'serve' -WorkingDirectory $here -WindowStyle Hidden
    Start-Sleep 3
    $after = @(Get-NetTCPConnection -LocalPort $localPort -State Listen -ErrorAction SilentlyContinue)
    if ($after.Count -gt 0) {
      $newPid = $after[0].OwningProcess
      $newProc = Get-CimInstance Win32_Process -Filter "ProcessId = $newPid" -ErrorAction SilentlyContinue
      $newCmd = if ($newProc) { [string]$newProc.CommandLine } else { '' }
      if (Test-CommandUsesPath $newCmd $dial) {
        $serviceOwned = $true
      } else {
        Add-Result 'FAIL' "Peer service: another process (PID $newPid) owns port $localPort after startup."
      }
    } else {
      Add-Result 'FAIL' "Peer service: failed to start on 127.0.0.1:$localPort (check ~/.session-dial/serve.log)"
    }
  }

  if ($serviceOwned) {
    # Only write the Startup shortcut and expose via Tailscale once this repo's own service owns local_port.
    $startup = [Environment]::GetFolderPath('Startup')
    $lnk = Join-Path $startup 'session-dial service.lnk'
    $shell = New-Object -ComObject WScript.Shell
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = $pyw
    $s.Arguments = "`"$dial`" serve"
    $s.WorkingDirectory = $here
    $s.WindowStyle = 7
    $s.Save()
    Add-Result 'OK' "Peer service: running on 127.0.0.1:$localPort and starts at sign-in"

    $ts = Get-Command tailscale -ErrorAction SilentlyContinue
    if ($ts) {
      $status = & tailscale serve status 2>&1 | Out-String
      $mapped = Test-TailscaleMapping $status $port $localPort
      if (-not $mapped) {
        if ($status -match ":$port(\b|/|\s|$)") {
          Add-Result 'FAIL' "Tailscale: port $port is already mapped to another backend. Run 'tailscale serve status' or change port in peers.json."
        } else {
          & tailscale serve --bg --http=$port "http://127.0.0.1:$localPort" *> $null
          $status = & tailscale serve status 2>&1 | Out-String
          $mapped = Test-TailscaleMapping $status $port $localPort
          Add-Result ($(if ($mapped) { 'OK' } else { 'FAIL' })) "Tailscale: port $port root '/' mapped to 127.0.0.1:$localPort (private tailnet only)"
        }
      } else {
        Add-Result 'OK' "Tailscale: port $port root '/' mapped to 127.0.0.1:$localPort (private tailnet only)"
      }
    } else {
      Add-Result 'FAIL' 'Tailscale: tailscale CLI not found on this PC (install Tailscale for multi-PC mode)'
    }
  } else {
    Add-Result 'SKIP' 'Tailscale: skipped until peer service ownership on local_port succeeds'
  }
} else {
  Add-Result 'INFO' 'Peer service: skipped (single-PC mode; copy peers.example.json to peers.json and rerun for multi-PC)'
}

Write-Host ''
Write-Host "session-dial setup on $env:COMPUTERNAME"
$results | ForEach-Object { Write-Host "  $_" }
$failed = @($results | Where-Object { $_ -like 'FAIL*' }).Count
Write-Host ''
if ($failed -eq 0) {
  $modeLabel = if ($multiPcMode) { '' } else { ' (single-PC mode)' }
  Write-Host "VERDICT: all set$modeLabel. Run 'python `"$dial`" doctor' to verify."
} else {
  Write-Host "VERDICT: $failed item(s) need attention (see FAIL lines)."
  exit 1
}
