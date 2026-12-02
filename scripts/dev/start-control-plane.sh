#!/bin/bash
set -e

# Resolve this checkout, not whichever repository the caller happens to be in.
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR" || exit 1

# Check if .env exists in workspace root
if [ ! -f "$ROOT_DIR/.env" ]; then
  echo "⚠️  Warning: .env not found in workspace root at $ROOT_DIR/.env"
  echo "📝 Please create a .env file if you need to set HINDSIGHT_CP_DATAPLANE_API_URL"
  echo "   Default will use http://localhost:8888"
  echo ""
fi

echo "🔨 Building TypeScript SDK first to ensure it's up to date..."
npm run build -w @mnemosight/client
echo "✅ SDK built successfully"
echo ""

echo "🚀 Starting Control Plane (Vite)..."
ENV_ARGS=()
if [ -f "$ROOT_DIR/.env" ]; then
  ENV_ARGS=("--env-file=$ROOT_DIR/.env")
fi

export PORT="$(node "${ENV_ARGS[@]}" -p "process.env.PORT || process.env.HINDSIGHT_CP_PORT || 9999")"
export HINDSIGHT_CP_DATAPLANE_API_URL="$(node "${ENV_ARGS[@]}" -p "process.env.HINDSIGHT_CP_DATAPLANE_API_URL || 'http://127.0.0.1:8888'")"

# Run dev server
npm run dev -w @mnemosight/control-plane
