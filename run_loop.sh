#!/data/data/com.termux/files/usr/bin/bash
# 每小時第 3 分鐘掃描一次，並在 http://127.0.0.1:8765 提供提示網頁
cd "$(dirname "$0")" || exit 1
mkdir -p logs www
if [ -f logs/loop.pid ] && kill -0 "$(cat logs/loop.pid)" 2>/dev/null; then
  echo "已經在執行中（PID $(cat logs/loop.pid)）"
  exit 0
fi
echo $$ > logs/loop.pid
[ -f "$HOME/.pumpfade_env" ] && . "$HOME/.pumpfade_env"
termux-wake-lock 2>/dev/null
if ! { [ -f logs/www.pid ] && kill -0 "$(cat logs/www.pid)" 2>/dev/null; }; then
  nohup python -m http.server 8765 --bind 127.0.0.1 -d www >/dev/null 2>&1 &
  echo $! > logs/www.pid
fi
while true; do
  python scan_lite.py >> logs/loop.log 2>&1
  [ -f ls_paper.py ] && python ls_paper.py >> logs/ls_loop.log 2>&1
  [ -f turtle_paper.py ] && python turtle_paper.py >> logs/tt_loop.log 2>&1
  [ -f mom_paper.py ] && python mom_paper.py >> logs/mm_loop.log 2>&1
  [ -f combo_paper.py ] && python combo_paper.py >> logs/cb_loop.log 2>&1
  now=$(date +%s)
  next=$(( (now / 3600 + 1) * 3600 + 180 ))
  sleep $(( next - now ))
done
