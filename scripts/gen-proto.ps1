$ErrorActionPreference = "Stop"

$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$ProtoDir = Join-Path $RepoRoot "proto"
$GoOutDir = Join-Path $RepoRoot "gen\go"
$TsOutDir = Join-Path $RepoRoot "packages\proto-ts\src\gen"

# Ensure tool paths are available if installed under D:\Apps
$ExtraPaths = @(
    "D:\Apps\go\bin",
    "D:\Apps\gopath\bin",
    "D:\Apps\protoc\bin"
)
foreach ($p in $ExtraPaths) {
    if ((Test-Path $p) -and ($env:PATH -notlike "*$p*")) {
        $env:PATH = "$p;$env:PATH"
    }
}

$Protoc = Get-Command protoc -ErrorAction Stop
$ProtocGenGo = Get-Command protoc-gen-go -ErrorAction Stop
$ProtocGenGoGrpc = Get-Command protoc-gen-go-grpc -ErrorAction Stop
$TsProtoPlugin = Join-Path $RepoRoot "packages\proto-ts\node_modules\.bin\protoc-gen-ts_proto.cmd"
if (-not (Test-Path $TsProtoPlugin)) {
    throw "protoc-gen-ts_proto.cmd not found at $TsProtoPlugin. Run 'npm install' inside packages/proto-ts first."
}

New-Item -ItemType Directory -Force -Path $GoOutDir | Out-Null
New-Item -ItemType Directory -Force -Path $TsOutDir | Out-Null

$ProtoFiles = Get-ChildItem -Path (Join-Path $ProtoDir "versus\v1") -Filter "*.proto" | ForEach-Object { $_.FullName }
if ($ProtoFiles.Count -eq 0) {
    throw "No .proto files found under $ProtoDir\versus\v1"
}

Write-Host "[gen-proto] Using protoc: $($Protoc.Source)"
Write-Host "[gen-proto] Generating Go protobuf & gRPC stubs -> $GoOutDir"
& $Protoc.Source `
    -I "$ProtoDir" `
    --plugin="protoc-gen-go=$($ProtocGenGo.Source)" `
    --plugin="protoc-gen-go-grpc=$($ProtocGenGoGrpc.Source)" `
    --go_out="$GoOutDir" `
    --go_opt=paths=source_relative `
    --go-grpc_out="$GoOutDir" `
    --go-grpc_opt=paths=source_relative `
    @ProtoFiles

if ($LASTEXITCODE -ne 0) { throw "Go protoc generation failed with exit code $LASTEXITCODE" }

Write-Host "[gen-proto] Generating TypeScript protobuf & grpc-js clients -> $TsOutDir"
& $Protoc.Source `
    -I "$ProtoDir" `
    --plugin="protoc-gen-ts_proto=$TsProtoPlugin" `
    --ts_proto_out="$TsOutDir" `
    --ts_proto_opt="outputServices=grpc-js,esModuleInterop=true,env=node,useOptionals=messages,forceLong=number" `
    @ProtoFiles

if ($LASTEXITCODE -ne 0) { throw "TypeScript protoc generation failed with exit code $LASTEXITCODE" }

Write-Host "[gen-proto] Codegen complete."
