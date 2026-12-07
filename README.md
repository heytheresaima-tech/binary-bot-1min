# Binary Bot 1 Min

AI-assisted **quantitative M1 signal analysis** for **manual** trading decisions. It reads market data
from a locally installed MetaTrader 5 terminal, evaluates five independent strategy modules through a
ten-layer validation pipeline and shows `CALL` / `PUT` / `NO SIGNAL` on a desktop dashboard.

> **Status: development (pre-release).** See `docs/PROJECT_STATUS.md` for the verified state of every
> requirement. This README is expanded as each phase lands.

* No broker integration, no order placement, no automation of any trading interface — by design.
* The Signal Quality Score is **not** a win probability and no performance is guaranteed.
