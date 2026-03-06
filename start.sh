#!/bin/bash
# Starts the FastAPI server and ngrok tunnel, then prints the public URL.
set -e

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR"

# Kill any leftover processes
pkill -f "uvicorn main:app" 2>/dev/null || true
pkill -f "ngrok http"       2>/dev/null || true
sleep 1

echo "Starting Uvicorn on :8000 ..."
.venv/bin/uvicorn main:app --host 0.0.0.0 --port 8000 --reload \
  > /tmp/buglify-server.log 2>&1 &
SERVER_PID=$!

sleep 2

echo "Starting ngrok tunnel ..."
ngrok http 8000 --log=stdout > /tmp/buglify-ngrok.log 2>&1 &
NGROK_PID=$!

sleep 3

PUBLIC_URL=$(curl -s http://localhost:4040/api/tunnels \
  | python3 -c "import sys,json; print(json.load(sys.stdin)['tunnels'][0]['public_url'])")

echo ""
echo "============================================"
echo "  Server PID : $SERVER_PID"
echo "  ngrok  PID : $NGROK_PID"
echo ""
echo "  Local  : http://localhost:8000"
echo "  Public : $PUBLIC_URL"
echo ""
echo "  Endpoints:"
echo "    GET  $PUBLIC_URL/health"
echo "    GET  $PUBLIC_URL/trial"
echo "    POST $PUBLIC_URL/trial/echo"
echo "    GET  $PUBLIC_URL/docs      (interactive API docs)"
echo "============================================"
echo ""
echo "Press Ctrl+C to stop."
trap "kill $SERVER_PID $NGROK_PID 2>/dev/null" INT TERM
wait $SERVER_PID
