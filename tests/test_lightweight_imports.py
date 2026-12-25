"""Pure stock-code and text helpers should not initialize network or rendering adapters."""
import subprocess
import sys
from pathlib import Path


def test_lightweight_entrypoints_do_not_load_adapters():
    subprocess.run(
        [sys.executable, "-c", """
import sys
from data_provider import is_hk_stock_code
from data_provider.base import normalize_stock_code
from src.formatters import strip_hidden_markdown_metadata
from src.share_image import _render_markdown_fragment
from src.search_service import fetch_url_content

assert normalize_stock_code("SH600519") == "600519"
assert is_hk_stock_code("00700") and is_hk_stock_code(stock_code="700.HK")
assert not is_hk_stock_code("600519")
assert strip_hidden_markdown_metadata("sample") == "sample"
assert "data_provider.efinance_fetcher" not in sys.modules
assert "data_provider.akshare_fetcher" not in sys.modules
assert "src.patches.eastmoney_patch" not in sys.modules
assert "markdown2" not in sys.modules
assert "newspaper" not in sys.modules
from data_provider import AkshareFetcher, EfinanceFetcher
from data_provider.akshare_fetcher import AkshareFetcher as Direct
assert AkshareFetcher is Direct and EfinanceFetcher.__name__ == 'EfinanceFetcher'
assert "src.patches.eastmoney_patch" not in sys.modules
"""],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
    )
