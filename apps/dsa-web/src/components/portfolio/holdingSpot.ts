import { suffixMarket } from '../../utils/stockCode';

/** Only the portfolio's USDT spot pairs encode a known quote and base asset. */
export function spotBaseAsset(market: string, symbol: string, currency: string): string | undefined {
  const code = symbol.trim().toUpperCase();
  if (market !== 'crypto' || currency !== 'USDT' || suffixMarket(code) !== 'CRYPTO') return;
  return code.slice(0, -currency.length);
}
