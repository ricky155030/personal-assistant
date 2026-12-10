import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from thinking_router import classify_thinking_level


def test_browser_control_routes_to_low_thinking():
    assert classify_thinking_level("幫我打開網頁看一下") == "low"
    assert classify_thinking_level("操作 Chrome 分頁點擊新增商品") == "low"
    assert classify_thinking_level("前往 https://seller.shopee.tw 填寫商品欄位") == "low"
    assert classify_thinking_level("用 browser-relay 截圖目前頁面") == "low"
    # 顯式 /high 或深度關鍵字仍維持高優先級
    assert classify_thinking_level("/high 幫我打開網頁") == "high"
    assert classify_thinking_level("詳細分析這個網頁的架構設計") == "high"
    # 一般知識問答維持 med
    assert classify_thinking_level("推薦幾款適合新生兒的推車") == "med"
