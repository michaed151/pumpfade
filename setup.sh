#!/data/data/com.termux/files/usr/bin/bash
# 拉盤放空提示：Termux 一行安裝／更新
# 用法：curl -fsSL https://raw.githubusercontent.com/michaed151/pumpfade/main/setup.sh -o setup.sh && bash setup.sh
REPO="michaed151/pumpfade"
BASE="https://raw.githubusercontent.com/$REPO/main"
DIR="$HOME/pumpfade"
FILES="strategy.py dashboard.py scan_lite.py ls_paper.py turtle_paper.py mom_paper.py combo_paper.py show3.py run_loop.sh tg_setup.py best_params.json config.example.json README.md"

fail() { echo; echo "安裝中斷：$1"; echo "請截圖這個畫面詢問提供者。"; exit 1; }

echo "=== 拉盤放空提示：安裝／更新 ==="
[ -d /data/data/com.termux ] || fail "請在 Android 手機的 Termux 裡執行。"

if command -v python >/dev/null 2>&1; then
  echo "[1/5] Python 已安裝"
else
  echo "[1/5] 安裝 Python（約 1-3 分鐘，畫面跑很多字是正常的）..."
  yes | pkg install python >/dev/null 2>&1 || fail "Python 安裝失敗，請確認網路後重試。"
fi

echo "[2/5] 下載程式 ..."
mkdir -p "$DIR/logs"
for f in $FILES; do
  curl -fsSL "$BASE/$f" -o "$DIR/$f.tmp" || fail "下載 $f 失敗，請確認網路。"
  mv "$DIR/$f.tmp" "$DIR/$f"
done
chmod +x "$DIR/run_loop.sh"
echo "$REPO" > "$DIR/.repo"

echo "[3/5] 資金設定 ..."
if [ ! -f "$DIR/config.json" ]; then
  read -r -p "合約帳戶資金多少 USDT？（用來算建議部位，直接按 Enter＝1000）: " EQ
  EQ="$(echo "$EQ" | tr -cd '0-9.')"
  [ -z "$EQ" ] && EQ=1000
  python - "$DIR" "$EQ" <<'PY'
import json, sys
d, eq = sys.argv[1], float(sys.argv[2])
c = json.load(open(f"{d}/config.example.json", encoding="utf-8"))
c["equity_usdt"] = eq
json.dump(c, open(f"{d}/config.json", "w", encoding="utf-8"), indent=2)
PY
  echo "  已設定資金 $EQ USDT（之後可用 pumpfade money 修改）"
else
  echo "  沿用原本的資金設定"
fi

echo "[4/5] 設定 Telegram 推播 ..."
python "$DIR/tg_setup.py"

echo "[5/5] 設定開機自動啟動，並開始執行 ..."
mkdir -p "$HOME/.termux/boot"
printf '#!/data/data/com.termux/files/usr/bin/sh\ntermux-wake-lock\nnohup "%s/run_loop.sh" >/dev/null 2>&1 &\n' "$DIR" > "$HOME/.termux/boot/start-pumpfade.sh"
chmod +x "$HOME/.termux/boot/start-pumpfade.sh"

# 方便指令：pumpfade
cat > "$PREFIX/bin/pumpfade" <<'CMD'
#!/data/data/com.termux/files/usr/bin/bash
DIR="$HOME/pumpfade"
stop() {
  for p in loop www; do
    [ -f "$DIR/logs/$p.pid" ] && kill "$(cat "$DIR/logs/$p.pid")" 2>/dev/null
    rm -f "$DIR/logs/$p.pid"
  done
}
start() { nohup "$DIR/run_loop.sh" >/dev/null 2>&1 & sleep 1; echo "已在背景執行。"; }
case "$1" in
  status)
    if [ -f "$DIR/logs/loop.pid" ] && kill -0 "$(cat "$DIR/logs/loop.pid")" 2>/dev/null; then
      echo "狀態：執行中"; else echo "狀態：沒有在執行（輸入 pumpfade restart 啟動）"; fi
    echo "最近幾次掃描："; tail -5 "$DIR/logs/scan.log" 2>/dev/null || echo "（還沒有紀錄）" ;;
  restart) stop; start ;;
  stop) stop; echo "已停止。" ;;
  log) tail -30 "$DIR/logs/loop.log" 2>/dev/null ;;
  web) termux-open-url http://127.0.0.1:8765 2>/dev/null || echo "用瀏覽器開 http://127.0.0.1:8765" ;;
  paper) cat "$DIR/logs/paper_trades.csv" 2>/dev/null || echo "還沒有結束的模擬交易。" ;;
  paper2)
    python -c "import json;s=json.load(open('$DIR/ls/state.json'));print(f\"策略二 資金 {s['equity']:.2f} USDT（起始 {s['start_equity']:.0f}），持倉 {len(s['positions'])} 筆\");[print(' ',p['symbol'],'多' if p['side']>0 else '空','進場',p['entry'],'停損',round(p['sl'],8),'停利',round(p['tp'],8)) for p in s['positions']]" 2>/dev/null || echo "策略二模擬盤還沒開始（第一次在下一根 4 小時 K 棒收盤後執行）"
    cat "$DIR/ls/paper_trades.csv" 2>/dev/null ;;
  paper3) python "$DIR/show3.py" ;;
  combo) python "$DIR/combo_paper.py" --show; tail -15 "$DIR/cb/trades.csv" 2>/dev/null ;;
  telegram) python "$DIR/tg_setup.py" --reset && stop && start ;;
  money)
    read -r -p "新的合約帳戶資金 USDT: " EQ
    python -c "import json,sys;p='$DIR/config.json';c=json.load(open(p));c['equity_usdt']=float('$EQ');json.dump(c,open(p,'w'),indent=2)" && echo "已更新。" ;;
  apr)
    read -r -p "目前 BYUSDT 年息幾 %（例如 6.6）: " APR
    python -c "import json;p='$DIR/config.json';c=json.load(open(p));c['byusdt_apr']=float('$APR');json.dump(c,open(p,'w'),indent=2)" && echo "已更新，策略三模擬盤從下一個交易日起用 $APR% 計息。" ;;
  update)
    curl -fsSL "https://raw.githubusercontent.com/$(cat "$DIR/.repo")/main/setup.sh" -o "$HOME/setup.sh" && exec bash "$HOME/setup.sh" ;;
  uninstall)
    stop; rm -f "$HOME/.termux/boot/start-pumpfade.sh"; echo "已停止並取消開機啟動。程式資料夾 ~/pumpfade 保留，要刪除請自行輸入 rm -r ~/pumpfade" ;;
  *)
    echo "pumpfade status     看是否在執行、最近掃描結果"
    echo "pumpfade web        打開提示網頁"
    echo "pumpfade paper      看策略一（小幣高空）模擬交易紀錄"
    echo "pumpfade paper2     看策略二（多空比大師）模擬資金、持倉與交易紀錄"
    echo "pumpfade paper3     看策略三（美股組合：動能70%＋海龜30%）模擬資金與持倉"
    echo "pumpfade combo      看合併模擬盤（三策略共用 3,000）"
    echo "pumpfade restart    重新啟動"
    echo "pumpfade update     更新到最新版本"
    echo "pumpfade telegram   重新設定 Telegram"
    echo "pumpfade money      修改資金"
    echo "pumpfade apr        設定 BYUSDT 年息（策略三模擬盤計息用）"
    echo "pumpfade log        看詳細紀錄（出問題時用）"
    echo "pumpfade stop       停止"
    echo "pumpfade uninstall  停止並取消開機啟動" ;;
esac
CMD
chmod +x "$PREFIX/bin/pumpfade"

pumpfade stop >/dev/null 2>&1
pumpfade restart >/dev/null 2>&1

echo
echo "=== 安裝完成 ==="
echo "第一次掃描約 3-10 分鐘，完成後 Telegram 會收到總表。"
echo "之後每小時自動掃描；有拉盤訊號會立刻推播，每天中午推一份總表。"
echo "看網頁：pumpfade web　｜　查狀態：pumpfade status　｜　所有指令：pumpfade"
echo "記得到手機設定把 Termux 的電池使用改成「不限制」。"
