# Build 1.0.0 with Windows .NET Framework. Reuse only the three verified runtimes.
# Resolve 1.0.0, then the verified 0.8.5 bootstrap, then standalone runtime archives.
param([switch]$CheckCompiler, [switch]$DryRun)
$ErrorActionPreference = 'Stop'
$project = [IO.Directory]::GetParent($PSScriptRoot).FullName
$output = Join-Path $project 'Microwell_Flow_v1.0.0.exe'
$compiler = @('FrameworkArm64', 'Framework64', 'Framework') |
    ForEach-Object { Join-Path $env:WINDIR "Microsoft.NET\$_\v4.0.30319\csc.exe" } |
    Where-Object { Test-Path -LiteralPath $_ } |
    Select-Object -First 1
if (-not $compiler) { throw 'Missing .NET Framework C# compiler.' }
$build = Join-Path ([IO.Path]::GetTempPath()) ('mw100-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $build | Out-Null
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$flags = @('/nologo','/codepage:65001','/utf8output','/target:winexe','/platform:anycpu','/optimize+',
           '/r:System.IO.Compression.dll',"/win32manifest:$PSScriptRoot\launcher.manifest",
           "/win32icon:$project\Microwell.ico")
$digests = @{
    # Standalone runtime resources from the pinned V0.8.5 release only.
    arm64 = @('c5e9a63a48be8d79dc1feb278b662d4c175e29d85c3f6d9b78274188d42407d3')
    x64 = @('b1c097afe84e1afe1fa435c81def1a519da3e0062f9a8fcf70a5335d100f86fe')
    x86 = @('f74be32fd7619c4e2f1692d158768d8e19c1909455a46e18af619b28bdf78439')
}
# If rebuilding from the released EXE, compare every runtime member except
# the application release metadata, regardless of ZIP timestamps or ordering.
$runtimeContent = @{
    arm64 = '3ece6e22e6e46c295288c22656b10c932402bb0567ee0a6f5625a80306e37495'
    x64 = '6520a1465d665f1704355675300f49bb3821040746cd66bbcfea24834cd2c1d5'
    x86 = '5d3c8b78d6178f81862f47dc322caf46f4e10d1000eca8639513a45b5dc7b408'
}
function Test-MicrowellRuntimeArchive($RuntimeFile, $Architecture) {
    $check = [IO.Compression.ZipFile]::OpenRead($RuntimeFile)
    try {
        $metadata = 0
        $members = [Collections.Generic.SortedDictionary[string,string]]::new([StringComparer]::Ordinal)
        foreach ($item in $check.Entries) {
            if ($item.FullName -ceq 'payload/BUILD_INFO.json') { $metadata++; continue }
            $stream = $item.Open()
            try {
                $members.Add($item.FullName, (Get-FileHash -InputStream $stream -Algorithm SHA256).Hash.ToLowerInvariant())
            } finally { $stream.Dispose() }
        }
        $text = [Text.StringBuilder]::new()
        foreach ($key in $members.Keys) { [void]$text.Append($members[$key]).Append('  ').Append($key).Append([char]10) }
        $memory = [IO.MemoryStream]::new([Text.Encoding]::UTF8.GetBytes($text.ToString()))
        try { $checksum = (Get-FileHash -InputStream $memory -Algorithm SHA256).Hash } finally { $memory.Dispose() }
        if ($metadata -ne 1 -or $checksum -ne $runtimeContent[$Architecture]) {
            throw "Invalid embedded runtime for $Architecture."
        }
    } finally { $check.Dispose() }
}
# The original pySerial 3.5 wheel has SPDX tags but no separate license file.
$serialLicense = @'
pySerial 3.5   https://github.com/pyserial/pyserial
Copyright (c) 2001-2020, Chris Liechti <cliechti@gmx.net>
All rights reserved.
SPDX-License-Identifier: BSD-3-Clause

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice,
   this list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.
3. Neither the name of the copyright holder nor the names of its
   contributors may be used to endorse or promote products derived from
   this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE
LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
POSSIBILITY OF SUCH DAMAGE.
'@
$temporaryExe = Join-Path $build 'Microwell_Flow_v1.0.0.exe'
try {
    if (-not $CheckCompiler) {
        $app = Join-Path $project 'payload\app'
        if (-not [IO.File]::Exists((Join-Path $app 'service_guard.py'))) { throw 'Missing recovery interlock.' }
        if (-not [IO.File]::Exists((Join-Path $app 'stats070.py'))) { throw 'Missing statistics module.' }
        if (-not [IO.File]::Exists((Join-Path $app 'tails077.py'))) { throw 'Missing dispense diagnostics.' }
        if (-not [IO.File]::Exists((Join-Path $app 'bundle077.py'))) { throw 'Missing diagnostic bundler.' }
        if (-not [IO.File]::Exists((Join-Path $app 'p8home079.py'))) { throw 'Missing P8 home checks.' }
        if (-not [IO.File]::Exists((Join-Path $app 'p1waste085.py'))) { throw 'Missing P1 diversion checks.' }
        if (-not [IO.File]::Exists((Join-Path $app 'comm083.py'))) { throw 'Missing communication review.' }
        if (-not [IO.File]::Exists((Join-Path $app 'outcome080.py'))) { throw 'Missing schedule result labels.' }
        foreach ($name in 'startup081.py', 'finish080.py','ab078.py','timeout078.py','guidance077.py','p8zero076.py','bypass075.py','center074.py','severe074.py','quick070.py','progress070.py','plan070.py','station060.py','pending060.py','resume060.py','welcome060.py','naming060.py','session060.py','responsive061.py','p0_review062.py','monitor.py','shell040.py','widgets.py','editor.py','ratepreview068.py','waste052.py','recovery051.py','__init__.py','__main__.py','rc_steps.py','rc_recover.py','rc_match.py','rc_panel.py','rc_route.py','rate_policy.py','application.py') {
            $entryPath = Join-Path $app "desktop\$name"
            if (-not [IO.File]::Exists($entryPath) -or [string]::IsNullOrWhiteSpace([IO.File]::ReadAllText($entryPath))) { throw "Missing or empty $name." }
        }
        $appVersion = [IO.File]::ReadAllText((Join-Path $app 'desktop\__init__.py'))
        if ($appVersion -cnotmatch '(?m)^VERSION = "0\.8\.5"\s*$') { throw 'Incorrect application version.' }
        $vendor = Join-Path $project 'payload\vendor'
        $wheelRecord = Join-Path $vendor 'pyserial-3.5.dist-info\RECORD'
        if ((Get-FileHash -LiteralPath $wheelRecord -Algorithm SHA256).Hash -ne
                'f744391b264f33b5a95fc5f2c3b3ab5539acae7dd0f6c3c99912920467cdc7b5') {
            throw 'Unrecognized pySerial 3.5 wheel record.'
        }
        $common = Join-Path $build 'common.zip'
        $zip = [IO.Compression.ZipFile]::Open($common, 'Create')
        try {
            # Only source modules, icon and verified wheel contents. No caches,
            # drafts, logs, runtime loose copies or user device information.
            $paths = @(Get-Item -LiteralPath (Join-Path $project 'Microwell.ico'))
            $developerOnly = @('bench040','simulator','recovery040','rc_reset','rc_verify','rehearse040','scalecheck','uitest')
            foreach ($folder in $app,(Join-Path $app 'desktop')) {
                $paths += Get-ChildItem -LiteralPath $folder -Filter '*.py' -File |
                    Where-Object { $developerOnly -notcontains $_.BaseName -and $_.Name -match '^[A-Za-z_][A-Za-z0-9_]*\.py$' } |
                    Sort-Object Name
            }
            foreach ($file in $paths) {
                $entry = $file.FullName.Substring($project.Length + 1).Replace('\','/')
                [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $file.FullName, $entry) | Out-Null
            }
            foreach ($row in (Import-Csv -LiteralPath $wheelRecord -Header 'File','Digest','Length' -Encoding UTF8)) {
                $file = Join-Path $vendor $row.File
                if ($row.File -ne 'pyserial-3.5.dist-info/RECORD') {
                    $digest = $row.Digest.Substring(7).Replace('-','+').Replace('_','/') + '='
                    $hex = [BitConverter]::ToString([Convert]::FromBase64String($digest)).Replace('-','')
                    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $hex) {
                        throw "pySerial file mismatch: $($row.File)"
                    }
                }
                [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $file, "payload/vendor/$($row.File)") | Out-Null
            }
            $notice = $zip.CreateEntry('payload/vendor/pyserial-3.5.dist-info/LICENSE.txt')
            $writer = [IO.StreamWriter]::new($notice.Open(), [Text.UTF8Encoding]::new($false))
            try { $writer.WriteLine($serialLicense) } finally { $writer.Dispose() }
        } finally { $zip.Dispose() }
        $flags += "/resource:$common,common.zip"
        $bundle = $null
        $bootstrap = Join-Path ([IO.Directory]::GetParent($project).FullName) 'base85\Microwell_Flow_v0.8.5.exe'
        if (-not [IO.File]::Exists($bootstrap)) {
            $bootstrap = Join-Path $project 'Microwell_Flow_v0.8.5.exe'
        }
        if ([IO.File]::Exists($output)) {
            $bundle = [Reflection.Assembly]::Load([IO.File]::ReadAllBytes($output))
            if ($bundle.GetName().Version -ne [version]'1.0.0.0' -or $bundle.GetName().Name -cne 'Microwell_Flow_v1.0.0') { throw 'Unexpected 1.0.0 source.' }
        } elseif ([IO.File]::Exists($bootstrap)) {
            $bytes = [IO.File]::ReadAllBytes($bootstrap)
            $memory = [IO.MemoryStream]::new($bytes)
            try { $digest = (Get-FileHash -InputStream $memory -Algorithm SHA256).Hash } finally { $memory.Dispose() }
            if ($digest -ne '0D1A2B63337FC30BA2E910BAA98BC86732FD41BA3C546AD493EDE4BB4352C663') {
                throw 'Unexpected 0.8.5 bootstrap digest.'
            }
            $bundle = [Reflection.Assembly]::Load($bytes)
            if ($bundle.GetName().Version -ne [version]'0.8.5.0' -or $bundle.GetName().Name -cne 'Microwell_Flow_v0.8.5') { throw 'Unexpected 0.8.5 source.' }
        }
        foreach ($arch in 'arm64','x64','x86') {
            $original = Join-Path $PSScriptRoot "$arch.zip"
            $runtime = Join-Path $build "$arch.zip"
            if (-not $bundle) {
                if (-not (Test-Path -LiteralPath $original -PathType Leaf)) { throw "Missing runtime archive for $arch." }
                [IO.File]::Copy($original, $runtime)
                if ($digests[$arch] -notcontains (Get-FileHash -LiteralPath $runtime -Algorithm SHA256).Hash) {
                    throw "Unrecognized runtime for $arch."
                }
            } else {
                $stream = $bundle.GetManifestResourceStream("$arch.zip")
                if (-not $stream) { throw "Missing runtime for $arch." }
                try {
                    $copy = [IO.File]::Open($runtime, [IO.FileMode]::CreateNew)
                    try { $stream.CopyTo($copy) } finally { $copy.Dispose() }
                } finally { $stream.Dispose() }
                Test-MicrowellRuntimeArchive $runtime $arch
            }
            $zip = [IO.Compression.ZipFile]::Open($runtime, 'Update')
            try {
                $meta = $zip.GetEntry('payload/BUILD_INFO.json')
                $reader = [IO.StreamReader]::new($meta.Open())
                try { $info = $reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
                if ($info.architecture -ne $arch -or $info.hardware_validated -ne $false -or $info.offline_preview -ne $false) {
                    throw "Unexpected metadata for $arch."
                }
                if ($info.pyserial_sha256 -ne 'c4451db6ba391ca6ca299fb3ec7bae67a5c55dde170964c7a14ceefec02f2cf0') {
                    throw "Invalid pySerial metadata for $arch."
                }
                $info.version = '1.0.0'
                $info.app = 'Microwell Flow Desktop'
                $info | Add-Member -NotePropertyName offline_preview -NotePropertyValue $false -Force
                $meta.Delete()
                $writer = [IO.StreamWriter]::new($zip.CreateEntry('payload/BUILD_INFO.json').Open(), [Text.UTF8Encoding]::new($false))
                try { $writer.Write(($info | ConvertTo-Json)) } finally { $writer.Dispose() }
            } finally { $zip.Dispose() }
            Test-MicrowellRuntimeArchive $runtime $arch
            $flags += "/resource:$runtime,$arch.zip"
        }
    }
    & $compiler @flags "/out:$temporaryExe" "$PSScriptRoot\Launcher.cs"
    if ($LASTEXITCODE -ne 0) { throw 'Compilation failed.' }
    if ($CheckCompiler) {
        Write-Output '1.0.0 launcher compile check passed. No application was packaged.'
    } else {
        # Validate the embedded resources before publishing. No entry point is run.
        $assembly = [Reflection.Assembly]::Load([IO.File]::ReadAllBytes($temporaryExe))
        if ($assembly.GetName().Version -ne [version]'1.0.0.0') { throw 'Assembly version mismatch.' }
        foreach ($name in 'common.zip','arm64.zip','x64.zip','x86.zip') {
            $stream = $assembly.GetManifestResourceStream($name)
            if (-not $stream) { throw "Resource $name was not embedded." }
            try {
                $originalHash = (Get-FileHash -LiteralPath (Join-Path $build $name)).Hash
                if ((Get-FileHash -InputStream $stream).Hash -ne $originalHash) { throw "Bad resource $name." }
            } finally { $stream.Dispose() }
        }
        if ($DryRun) {
            Write-Output '1.0.0 compile and resource checks passed. No application was published or started.'
        } else {
            [IO.File]::Copy($temporaryExe, $output, $true)
            Get-FileHash -LiteralPath $output -Algorithm SHA256
        }
    }
} finally {
    foreach ($file in 'arm64.zip','x64.zip','x86.zip','common.zip','Microwell_Flow_v1.0.0.exe') {
        [IO.File]::Delete((Join-Path $build $file))
    }
    if ([IO.Directory]::Exists($build) -and [IO.Directory]::GetFileSystemEntries($build).Length -eq 0) {
        [IO.Directory]::Delete($build)
    }
}
