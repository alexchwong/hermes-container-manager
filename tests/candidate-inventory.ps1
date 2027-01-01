# Read the embedded payload without starting either Windows installer.
$ErrorActionPreference = 'Stop'
foreach ($arch in 'x64','arm64') {
    $installer = (Resolve-Path "native/hermes-container-manager-windows-$arch.exe").Path
    $stream = [Reflection.Assembly]::LoadFile($installer).GetManifestResourceStream('hcm-installer-payload')
    if (!$stream) { throw "Missing installer resource for $arch" }
    try {
        $payload = [IO.Compression.ZipArchive]::new($stream, [IO.Compression.ZipArchiveMode]::Read)
        try {
            $entry = @($payload.Entries | Where-Object FullName -CEQ 'backend.tar')
            if ($entry.Count -ne 1) { throw "Expected one backend for $arch" }
            $destination = Join-Path $env:RUNNER_TEMP "backend-$arch.tar"
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry[0], $destination)
        } finally { $payload.Dispose() }
    } finally { $stream.Dispose() }
}
