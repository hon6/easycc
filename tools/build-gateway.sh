#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/vm/host/gateway"
os="${1:-$(go env GOOS)}"
arch="${2:-$(go env GOARCH)}"
mkdir -p "$ROOT/dist/bin"
CGO_ENABLED=0 GOOS="$os" GOARCH="$arch" go build -mod=readonly -trimpath -ldflags='-s -w' -o "$ROOT/dist/bin/$os-$arch" .
