import os
import time
from decimal import Decimal, ROUND_DOWN
from typing import Optional
import pandas as pd
from dotenv import load_dotenv
from binance.client import Client
from trading.services.binance_ws import ws_manager

load_dotenv()

_EXCHANGE_INFO_CACHE: dict[tuple[bool, bool, str], tuple[float, dict]] = {}
_EXCHANGE_INFO_TTL_SECONDS = 300.0


def _env_true(name: str) -> bool:
    return os.getenv(name, "false").lower() in ("true", "1", "yes")


class BinanceService:
    """
    Binance USDⓈ-M Futures / Spot client.

    Can be initialized from a TradingAccount record via BinanceService.from_account(account)
    or from environment variables as a fallback.
    """

    def __init__(
        self,
        api_key: str = "",
        api_secret: str = "",
        testnet: Optional[bool] = None,
        demo: Optional[bool] = None,
        market: Optional[str] = None,
        leverage: Optional[int] = None,
        allow_env_credentials: bool = True,
        portfolio_margin: bool = False,
    ):
        if allow_env_credentials:
            self.api_key = api_key or os.getenv("BINANCE_API_KEY", "")
            self.api_secret = api_secret or os.getenv("BINANCE_API_SECRET", "")
        else:
            self.api_key = api_key or ""
            self.api_secret = api_secret or ""

        self.demo = _env_true("BINANCE_DEMO") if demo is None else bool(demo)
        env_testnet = _env_true("BINANCE_TESTNET") if testnet is None else bool(testnet)
        self.testnet = env_testnet and not self.demo
        self.portfolio_margin = bool(portfolio_margin) and not self.demo and not self.testnet
        self._pm_hedge: Optional[bool] = None
        self.market = (market or os.getenv("BINANCE_MARKET", "futures")).lower()
        if leverage is not None:
            self.leverage = int(leverage)
        else:
            try:
                self.leverage = int(os.getenv("BINANCE_FUTURES_LEVERAGE", "5"))
            except ValueError:
                self.leverage = 5

        self.client = Client(
            api_key=self.api_key,
            api_secret=self.api_secret,
            testnet=self.testnet,
            demo=self.demo,
            ping=False,
            requests_params={"timeout": 25},
        )

    @classmethod
    def from_account(cls, account, environment: Optional[str] = None) -> "BinanceService":
        """Build a BinanceService bound to a specific TradingAccount.

        Pass ``environment`` to override the account's default environment so the
        same account can expose both Demo and Live credentials.
        """
        env = (environment or getattr(account, "environment", "PAPER") or "PAPER").upper()
        if env == "PAPER":
            api_key, api_secret = "", ""
        elif env in ("DEMO", "TESTNET"):
            api_key, api_secret = account.credentials_for("DEMO")
        else:
            api_key, api_secret = account.credentials_for("LIVE")
        return cls(
            api_key=api_key or "",
            api_secret=api_secret or "",
            demo=(env == "DEMO"),
            testnet=(env == "TESTNET"),
            market=getattr(account, "market", "futures"),
            leverage=getattr(account, "leverage", 5),
            allow_env_credentials=False,
            portfolio_margin=(env == "LIVE") and bool(getattr(account, "portfolio_margin", False)),
        )

    @classmethod
    def for_account_env(cls, account, environment: str) -> "BinanceService":
        """Build a client for a specific environment (DEMO/TESTNET/LIVE) of an account."""
        return cls.from_account(account, environment=environment)

    @classmethod
    def for_bot(cls, bot_config) -> "BinanceService":
        """Build a BinanceService for a BotConfig, using its TradingAccount if attached.

        When the account has live credentials, market data/primary client use
        mainnet so every symbol (including mainnet-only ones) is available.
        Demo/Live order mirrors are built explicitly from their own key pairs.
        """
        account = getattr(bot_config, "account", None)
        if account is not None:
            wants_live = bool(getattr(bot_config, "execute_live", False)) or (account.environment or "").upper() == "LIVE"
            if account.has_live_credentials and wants_live:
                return cls.from_account(account, environment="LIVE")
            return cls.from_account(account)
        return cls()

    @property
    def is_authenticated(self) -> bool:
        return bool(self.api_key and self.api_secret)

    @property
    def is_futures(self) -> bool:
        return self.market == "futures"

    @property
    def is_demo(self) -> bool:
        """True when orders target a demo/testnet account instead of mainnet."""
        return self.demo or self.testnet

    def _pm_is_hedge(self) -> bool:
        """True when the Portfolio Margin account uses hedge (dual-side) position mode."""
        if self._pm_hedge is None:
            try:
                r = self.client.papi_get_um_position_side_dual()
                self._pm_hedge = bool(r.get("dualSidePosition"))
            except Exception:
                self._pm_hedge = False
        return self._pm_hedge

    def test_connection(self) -> tuple[bool, str, Optional[float]]:
        """
        Verify credentials and exchange connectivity for this client.
        Returns (ok, message, usdt_balance).
        """
        if not self.is_authenticated:
            return False, "API Key or Secret is missing (Paper mode only).", None

        try:
            if self.is_futures and self.portfolio_margin:
                acc = self.client.papi_get_um_account()
                usdt_bal = 0.0
                for a in acc.get("assets", []):
                    if a.get("asset") == "USDT":
                        usdt_bal = float(a.get("crossWalletBalance", 0) or 0)
                        break
                return True, f"Live Portfolio-Margin Futures connected. USDT: ${usdt_bal:,.2f}", usdt_bal

            if self.is_futures:
                balances = self.client.futures_account_balance()
                usdt_bal = 0.0
                for b in balances:
                    if b.get("asset") == "USDT":
                        usdt_bal = float(b.get("availableBalance", b.get("balance", 0)))
                        break
                env_label = "Demo Futures" if self.demo else ("Futures Testnet" if self.testnet else "Live Futures")
                return True, f"{env_label} connected. Available USDT: ${usdt_bal:,.2f}", usdt_bal

            acc = self.client.get_account()
            usdt_bal = 0.0
            for b in acc.get("balances", []):
                if b.get("asset") == "USDT":
                    usdt_bal = float(b.get("free", 0))
                    break
            env_label = "Spot Demo" if self.demo else ("Spot Testnet" if self.testnet else "Live Spot")
            return True, f"{env_label} connected. Free USDT: ${usdt_bal:,.2f}", usdt_bal
        except Exception as exc:
            return False, str(exc), None

    @staticmethod
    def _klines_to_dataframe(raw_klines) -> pd.DataFrame:
        columns = [
            "open_time", "open", "high", "low", "close", "volume",
            "close_time", "quote_asset_volume", "number_of_trades",
            "taker_buy_base_asset_volume", "taker_buy_quote_asset_volume", "ignore",
        ]
        df = pd.DataFrame(raw_klines, columns=columns)
        df = df[["open_time", "open", "high", "low", "close", "volume"]].copy()
        df["datetime"] = pd.to_datetime(df["open_time"], unit="ms", utc=True)
        df.set_index("datetime", inplace=True)
        df.drop(columns=["open_time"], inplace=True)
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = df[col].astype(float)
        return df

    def fetch_klines(self, symbol: str = "BTCUSDT", interval: str = "15m", lookback: str = "3 days ago UTC") -> pd.DataFrame:
        sym = symbol.upper()
        env_key = (self.demo, self.testnet, self.market)
        ws_manager.subscribe_kline(env_key, sym, interval)

        cached_df = ws_manager.get_cached_klines(env_key, sym, interval)
        if cached_df is not None and not cached_df.empty:
            return cached_df

        err_key = ("klines", env_key, sym, interval)
        cooldown_err = ws_manager.get_error_cooldown(err_key)
        if cooldown_err is not None:
            raise RuntimeError(cooldown_err)

        try:
            if self.is_futures:
                # Futures klines ignore start_str; request the most recent window.
                raw_klines = self.client.futures_klines(symbol=sym, interval=interval, limit=1500)
            else:
                raw_klines = self.client.get_historical_klines(
                    symbol=sym,
                    interval=interval,
                    start_str=lookback,
                )
        except Exception as exc:
            ws_manager.set_error_cooldown(err_key, exc, default_ttl=30.0)
            raise

        if not raw_klines:
            raise ValueError(f"No kline data returned from Binance for {sym} ({interval})")

        df = self._klines_to_dataframe(raw_klines)
        ws_manager.set_klines(env_key, sym, interval, df)
        return df

    def fetch_klines_history(self, symbol: str = "BTCUSDT", interval: str = "15m", limit: int = 10000) -> pd.DataFrame:
        """Fetch paginated klines (up to ``limit``) for charting/history.

        Bypasses the WebSocket kline cache so the full window is returned.
        """
        sym = symbol.upper()
        limit = int(limit)
        if not self.is_futures or limit <= 1500:
            return self.fetch_klines(symbol=sym, interval=interval)

        rows = []
        end = None
        while len(rows) < limit:
            n = min(1500, limit - len(rows))
            try:
                if end is not None:
                    batch = self.client.futures_klines(symbol=sym, interval=interval, limit=n, endTime=end)
                else:
                    batch = self.client.futures_klines(symbol=sym, interval=interval, limit=n)
            except Exception:
                if rows:
                    break
                raise
            if not batch:
                break
            rows = batch + rows
            end = batch[0][0] - 1

        if not rows:
            raise ValueError(f"No kline data returned from Binance for {sym} ({interval})")
        return self._klines_to_dataframe(rows)

    def get_ticker_price(self, symbol: str = "BTCUSDT") -> float:
        sym = symbol.upper()
        env_key = (self.demo, self.testnet, self.market)
        ws_manager.subscribe_ticker(env_key, sym)

        cached_price = ws_manager.get_cached_price(env_key, sym)
        if cached_price is not None:
            return cached_price

        err_key = ("price", env_key, sym)
        cooldown_err = ws_manager.get_error_cooldown(err_key)
        if cooldown_err is not None:
            raise RuntimeError(cooldown_err)

        try:
            if self.is_futures:
                ticker = self.client.futures_symbol_ticker(symbol=sym)
            else:
                ticker = self.client.get_symbol_ticker(symbol=sym)
            price = float(ticker["price"])
        except Exception as exc:
            ws_manager.set_error_cooldown(err_key, exc, default_ttl=30.0)
            raise

        ws_manager.set_price(env_key, sym, price)
        return price

    def get_account_balances(self, symbol: str = "BTCUSDT") -> dict:
        """Fetch free USDT and open position size for the symbol (WebSocket-backed with REST fallback)."""
        if not self.is_authenticated:
            return {"usdt": None, "asset": None}

        sym = symbol.upper()
        acct_key = (self.api_key, self.demo, self.testnet, self.market)
        if not self.portfolio_margin:
            ws_manager.subscribe_user_stream(acct_key, self.api_secret)

        if not self.portfolio_margin:
            cached_bal = ws_manager.get_account_balance_for_symbol(acct_key, sym, self.is_futures)
            if cached_bal is not None:
                return cached_bal

        err_key = ("balance", acct_key)
        cooldown_err = ws_manager.get_error_cooldown(err_key)
        if cooldown_err is not None:
            raise RuntimeError(cooldown_err)

        try:
            if self.is_futures and self.portfolio_margin:
                usdt_bal = None
                acc = self.client.papi_get_um_account()
                for a in acc.get("assets", []):
                    if a.get("asset") == "USDT":
                        usdt_bal = float(a.get("crossWalletBalance", 0) or 0)
                        break
                positions: dict[str, float] = {}
                position_details: list[dict] = []
                try:
                    for p in self.client.papi_get_um_position_risk():
                        amt = float(p.get("positionAmt", 0) or 0)
                        if amt:
                            p_sym = (p.get("symbol") or "").upper()
                            side = p.get("positionSide") or ("LONG" if amt > 0 else "SHORT")
                            positions[p_sym] = abs(amt)
                            position_details.append({
                                "symbol": p_sym,
                                "side": side,
                                "qty": abs(amt),
                                "entry_price": float(p.get("entryPrice", 0) or 0),
                                "mark_price": float(p.get("markPrice", 0) or 0),
                                "unrealized_pnl": float(p.get("unRealizedProfit", 0) or 0),
                            })
                except Exception:
                    pass
                ws_manager.set_account_snapshot(
                    acct_key, usdt_bal, positions=positions, position_details=position_details
                )
                return {"usdt": usdt_bal, "asset": positions.get(sym)}

            if self.is_futures:
                usdt_bal = None
                for b in self.client.futures_account_balance():
                    if b.get("asset") == "USDT":
                        usdt_bal = float(b.get("availableBalance", b.get("balance", 0)))
                        break
                positions: dict[str, float] = {}
                position_details: list[dict] = []
                try:
                    for p in self.client.futures_position_information():
                        p_sym = (p.get("symbol") or "").upper()
                        amt = float(p.get("positionAmt", 0))
                        if p_sym and amt:
                            positions[p_sym] = abs(amt)
                            position_details.append({
                                "symbol": p_sym,
                                "side": "LONG" if amt > 0 else "SHORT",
                                "qty": abs(amt),
                                "entry_price": float(p.get("entryPrice", 0) or 0),
                                "mark_price": float(p.get("markPrice", 0) or 0),
                                "unrealized_pnl": float(p.get("unRealizedProfit", 0) or 0),
                            })
                except Exception:
                    pass
                ws_manager.set_account_snapshot(
                    acct_key, usdt_bal, positions=positions, position_details=position_details
                )
                return {"usdt": usdt_bal, "asset": positions.get(sym)}

            base_asset = sym[:-4] if sym.endswith("USDT") else sym
            acc = self.client.get_account()
            usdt_bal = None
            spot_balances: dict[str, float] = {}
            for b in acc.get("balances", []):
                asset_name = (b.get("asset") or "").upper()
                free_val = float(b["free"])
                if asset_name == "USDT":
                    usdt_bal = free_val
                elif asset_name and free_val > 0:
                    spot_balances[asset_name] = free_val
            ws_manager.set_account_snapshot(acct_key, usdt_bal, spot=spot_balances)
            return {"usdt": usdt_bal, "asset": spot_balances.get(base_asset)}
        except Exception as exc:
            ws_manager.set_error_cooldown(err_key, exc, default_ttl=30.0)
            raise

    def get_exchange_positions(self) -> list[dict]:
        """Return open exchange positions for this authenticated account."""
        if not self.is_authenticated:
            return []
        if self.portfolio_margin:
            try:
                details = []
                for p in self.client.papi_get_um_position_risk():
                    amt = float(p.get("positionAmt", 0) or 0)
                    if amt:
                        p_sym = (p.get("symbol") or "").upper()
                        details.append({
                            "symbol": p_sym,
                            "side": p.get("positionSide") or ("LONG" if amt > 0 else "SHORT"),
                            "qty": abs(amt),
                            "entry_price": float(p.get("entryPrice", 0) or 0),
                            "mark_price": float(p.get("markPrice", 0) or 0),
                            "unrealized_pnl": float(p.get("unRealizedProfit", 0) or 0),
                        })
                return details
            except Exception:
                return []
        acct_key = (self.api_key, self.demo, self.testnet, self.market)
        return ws_manager.get_account_positions(acct_key)

    def _get_cached_futures_exchange_info(self) -> dict:
        cache_key = (self.demo, self.testnet, self.market)
        now = time.monotonic()
        cached = _EXCHANGE_INFO_CACHE.get(cache_key)
        if cached and (now - cached[0]) < _EXCHANGE_INFO_TTL_SECONDS:
            return cached[1]
        info = self.client.futures_exchange_info()
        _EXCHANGE_INFO_CACHE[cache_key] = (now, info)
        return info

    def round_quantity(self, symbol: str, raw_qty: Decimal) -> Decimal:
        """Floor quantity to the symbol's Binance LOT_SIZE stepSize (falls back to 5 decimals)."""
        try:
            if self.is_futures:
                info = self._get_cached_futures_exchange_info()
                for s in info.get("symbols", []):
                    if s.get("symbol") == symbol:
                        for f in s.get("filters", []):
                            if f.get("filterType") == "LOT_SIZE":
                                step = Decimal(str(f["stepSize"])).normalize()
                                return (raw_qty / step).to_integral_value(rounding=ROUND_DOWN) * step
            else:
                info = self.client.get_symbol_info(symbol)
                if info:
                    for f in info.get("filters", []):
                        if f.get("filterType") == "LOT_SIZE":
                            step = Decimal(str(f["stepSize"])).normalize()
                            return (raw_qty / step).to_integral_value(rounding=ROUND_DOWN) * step
        except Exception:
            pass
        return raw_qty.quantize(Decimal("0.00001"), rounding=ROUND_DOWN)

    def validate_futures_order(self, symbol: str, quantity: Decimal, price: Decimal) -> tuple[bool, str]:
        """Pre-flight check against cached Binance Futures LOT_SIZE and MIN_NOTIONAL filters."""
        if not self.is_futures:
            return True, ""
        try:
            info = self._get_cached_futures_exchange_info()
            sym_info = next((s for s in info.get("symbols", []) if s.get("symbol") == symbol.upper()), None)
            if sym_info is None:
                return True, ""
            min_qty = None
            min_notional = None
            for f in sym_info.get("filters", []):
                ft = f.get("filterType")
                if ft == "LOT_SIZE" and f.get("minQty") is not None:
                    min_qty = Decimal(str(f["minQty"]))
                elif ft == "MIN_NOTIONAL" and f.get("notional") is not None:
                    min_notional = Decimal(str(f["notional"]))
            if min_qty is not None and quantity < min_qty:
                return False, f"Order qty {quantity} is below Binance minQty {min_qty} for {symbol}."
            if min_notional is not None and price > 0:
                notional = quantity * price
                if notional < min_notional:
                    return False, (
                        f"Order notional ${notional:.2f} is below Binance MIN_NOTIONAL ${min_notional} for {symbol}."
                    )
        except Exception:
            pass
        return True, ""

    def set_leverage(self, symbol: str = "BTCUSDT") -> Optional[dict]:
        """Set configured futures leverage (no-op for spot or unauthenticated clients)."""
        if self.is_futures and self.is_authenticated:
            if self.portfolio_margin:
                # Never alter leverage on a shared Portfolio Margin account: the
                # user may have manual positions at a different leverage.
                return None
            try:
                return self.client.futures_change_leverage(symbol=symbol, leverage=self.leverage)
            except Exception:
                return None
        return None

    def place_market_order(self, symbol: str, side: str, quantity: Decimal, reduce_only: bool = False) -> dict:
        """Execute a market order (futures or spot, depending on market setting)."""
        if self.is_futures and self.portfolio_margin:
            params = {
                "symbol": symbol,
                "side": side,
                "type": Client.ORDER_TYPE_MARKET,
                "quantity": float(quantity),
                "newOrderRespType": "RESULT",
            }
            if self._pm_is_hedge():
                is_buy = side == Client.SIDE_BUY
                # Close = opposite side of the position; open = same side.
                params["positionSide"] = "LONG" if (is_buy != reduce_only) else "SHORT"
            elif reduce_only:
                params["reduceOnly"] = "true"
            return self.client.papi_create_um_order(**params)

        if self.is_futures:
            params = {
                "symbol": symbol,
                "side": side,
                "type": Client.ORDER_TYPE_MARKET,
                "quantity": float(quantity),
            }
            if reduce_only:
                params["reduceOnly"] = "true"
            return self.client.futures_create_order(**params)

        return self.client.create_order(
            symbol=symbol,
            side=side,
            type=Client.ORDER_TYPE_MARKET,
            quantity=float(quantity),
        )
