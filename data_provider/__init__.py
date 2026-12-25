# -*- coding: utf-8 -*-
"""
===================================
数据源策略层 - 包初始化
===================================

本包实现策略模式管理多个数据源，实现：
1. 统一的数据获取接口
2. 自动故障切换
3. 防封禁流控策略

数据源优先级由各 Fetcher 和运行配置共同决定：
- Efinance、AkShare、Pytdx、Baostock、YFinance、Tencent 为基础回退链；
- 配置密钥后，HiThink Financial API、Tushare、TickFlow、Longbridge、
  Finnhub、Alpha Vantage 等可选来源才会注册；
- 数字越小越优先，同优先级按初始化顺序排列；
- 跨市场请求还会按各来源支持的市场进行过滤。
"""

from importlib import import_module

from .base import BaseFetcher, DataFetcherManager, _is_hk_market
from .us_index_mapping import is_us_index_code, is_us_stock_code, get_us_index_yf_symbol, US_INDEX_MAPPING

# Configuration and calendar helpers import this package before any provider
# is selected. Keep the public fetcher imports without initializing every SDK.
_FETCHERS = {
    "EfinanceFetcher": "efinance_fetcher",
    "TencentFetcher": "tencent_fetcher",
    "AkshareFetcher": "akshare_fetcher",
    "TushareFetcher": "tushare_fetcher",
    "PytdxFetcher": "pytdx_fetcher",
    "BaostockFetcher": "baostock_fetcher",
    "YfinanceFetcher": "yfinance_fetcher",
    "LongbridgeFetcher": "longbridge_fetcher",
    "FinnhubFetcher": "finnhub_fetcher",
    "AlphaVantageFetcher": "alphavantage_fetcher",
    "HiThinkFinanceFetcher": "hithink_finance_fetcher",
    "ApocDataMacroFetcher": "apocdata_macro_fetcher",
    "FredMacroFetcher": "fred_macro_fetcher",
}


def __getattr__(name):
    if name not in _FETCHERS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    fetcher = getattr(import_module(f".{_FETCHERS[name]}", __name__), name)
    globals()[name] = fetcher
    return fetcher


def is_hk_stock_code(stock_code: str) -> bool:
    return _is_hk_market(stock_code)


__all__ = [
    'BaseFetcher',
    'DataFetcherManager',
    *_FETCHERS,
    'is_us_index_code',
    'is_us_stock_code',
    'is_hk_stock_code',
    'get_us_index_yf_symbol',
    'US_INDEX_MAPPING',
]
