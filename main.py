#!/usr/bin/env python3
"""Pump.fun 6h paper sprint: early organic-interest sniper.

Strategy, in one paragraph: watch every new coin for its first three slots
after creation. Enter only when the launch looks organic: at least six
distinct non-creator buyers, the creator has not sold, the creator's own buy
is small, the real quote reserves sit between 1 and 30 SOL, and the net flow
over the last ten slots is not negative. Buy once per coin, sized at the
smaller of 0.15 SOL and 1% of the real quote reserves (never under 0.01 SOL).
Exit on a 7% take-profit (proceeds against cost plus the buy's transaction
fee) or after 250 slots, whichever comes first. No stop loss, no adds, no
partial sells, no exit on a creator sale. At most five open positions and
sixteen orders per batch.

Wire: this file speaks agent-fun/replay/v2 directly on stdin/stdout, standard
library only. One JSON line in per harness message (hello, batch, done), one
reply line out per batch. All decisions are integer arithmetic over the
batch's own data; no clock, no randomness, no environment reads, so two runs
over the same data produce identical replies.
"""

import json
import re
import sys

PROTOCOL = "agent-fun/replay/v2"
BPS = 10_000

# --- strategy constants (lamports unless noted) -------------------------
STAKE = 150_000_000            # 0.15 SOL target buy size
MIN_BUY = 10_000_000           # 0.01 SOL: smallest buy worth a round trip
MIN_RQ = 1_000_000_000         # 1 SOL of real quote reserves
MAX_RQ = 30_000_000_000        # 30 SOL of real quote reserves
MAX_DEV_BUY = 2_500_000_000    # 2.5 SOL: creator buy above this smells staged
MIN_BUYERS = 6                 # distinct non-creator buyers in the first slots
FLOW_WINDOW = 10               # slots of recent flow the entry checks
TP_BPS = 700                   # take profit: +7% over cost plus tx fee
MAX_HOLD = 250                 # slots from the buy fill to the forced exit
MAX_AGE = 3                    # enter only within 3 slots of the CreateEvent
SLIPPAGE_BPS = 10_000          # accept any fill price (the curve is the price)

_MINT_RE = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
_CID_RE = re.compile(r"[A-Za-z0-9-][A-Za-z0-9_-]{0,63}")


def ceil_div(a, b):
    return -(-a // b)


def sell_proceeds(tokens, vq, vt, proto_bps, creator_bps, tx_fee):
    """Lamports a full sell of `tokens` returns, curve fees and tx fee out."""
    if tokens <= 0 or vt <= 0 or vq <= 0:
        return 0
    q = (tokens * vq) // (vt + tokens)
    fee = ceil_div(q * proto_bps, BPS) + ceil_div(q * creator_bps, BPS)
    return q - fee - tx_fee


class Tape:
    """Per-coin launch tape: who bought, who sold, and the recent flow."""

    __slots__ = ("mint", "create_slot", "creator", "dev_buy", "buyers",
                 "dev_sold", "recent", "complete")

    def __init__(self, mint, create_slot, creator):
        self.mint = mint
        self.create_slot = create_slot
        self.creator = creator
        self.dev_buy = 0
        self.buyers = set()
        self.dev_sold = False
        self.recent = []          # (slot, is_buy, sol_lamports), arrival order
        self.complete = False

    def on_trade(self, slot, is_buy, sol, user):
        if is_buy:
            if user == self.creator:
                self.dev_buy += sol
            else:
                self.buyers.add(user)
        elif user == self.creator:
            self.dev_sold = True
        self.recent.append((slot, is_buy, sol))

    def flow(self, slot):
        """Net SOL bought minus sold over the last FLOW_WINDOW slots."""
        lo = slot - FLOW_WINDOW
        net = 0
        for (s, is_buy, sol) in self.recent:
            if s >= lo:
                net += sol if is_buy else -sol
        return net


class Bot:
    def __init__(self, hello):
        self.hello = hello
        caps = hello["caps"]
        self.max_positions = int(caps["max_open_positions"])
        self.max_order_bps = int(caps["max_order_bps_of_real_reserve"])
        self.max_orders = int(caps["max_orders_per_batch"])
        fees = hello["fees"]
        self.tx_fee = int(fees["base_fee_lamports"]) + int(fees["priority_fee_lamports"])
        self.proto_bps = int(fees["protocol_bps_fallback"])
        self.creator_bps = int(fees["creator_bps_fallback"])
        self.cash = int(hello["capital"]["lamports"])
        self.seq = -1
        self.slot = -1
        # mint -> [tokens, cost_lamports] (authoritative, from the account)
        self.positions = {}
        # mint -> slot of the buy fill that opened the current position
        self.open_slot = {}
        # mint -> tx fees paid on the buys that opened the current position
        self.tx_paid = {}
        # mint -> [vq, vt, rq, rt, slot, complete] latest recorded reserves
        self.curves = {}
        # mint -> Tape, insertion order (== first-seen order)
        self.tapes = {}
        # mint -> [vq, vt, slot] latest mark (offset reserves: the true exit price)
        self.marks = {}
        # client_id -> order dict, in send order
        self.pending = {}
        # mint -> side of the pending order on it (at most one order per mint)
        self.pending_mint = {}
        self.next_id = 1
        self.n_buys = 0
        self.n_sells = 0

    # -- wire state ------------------------------------------------------
    def apply_batch(self, batch):
        self.seq = batch["seq"]
        self.slot = batch["slot"]
        for f in batch["fills"]:
            cid = f["client_id"]
            mine = self.pending.pop(cid, None)
            if mine is not None:
                # the fill is the resolution of one of my orders
                self.pending_mint.pop(f["mint"], None)
            if f["status"] != "filled":
                continue
            mint = f["mint"]
            if cid.startswith("_"):
                # harness close (complete / flatten / writeoff): position is gone
                self.open_slot.pop(mint, None)
                self.tx_paid.pop(mint, None)
            elif f["side"] == "buy":
                if mint not in self.open_slot:
                    self.open_slot[mint] = int(f["slot"])
                self.tx_paid[mint] = self.tx_paid.get(mint, 0) + int(f["tx_fee_lamports"])
        self.cash = int(batch["account"]["cash_lamports"])
        held = {}
        for p in batch["account"]["positions"]:
            tokens = int(p["token_amount"])
            if tokens > 0:
                held[p["mint"]] = [tokens, int(p["cost_lamports"])]
        self.positions = held
        for mint in list(self.open_slot):
            if mint not in held:
                del self.open_slot[mint]
                self.tx_paid.pop(mint, None)
        for m in batch["marks"]:
            mint = m["mint"]
            prev = self.marks.get(mint)
            if prev is not None and int(m["slot"]) < prev[2]:
                continue
            self.marks[mint] = [int(m["virtual_quote_reserves"]),
                                int(m["virtual_token_reserves"]),
                                int(m["slot"])]
        for e in batch["events"]:
            kind = e["event"]
            mint = e["mint"]
            if kind == "CreateEvent":
                self.curves[mint] = [int(e["virtual_quote_reserves"]),
                                     int(e["virtual_token_reserves"]),
                                     0,
                                     int(e["real_token_reserves"]),
                                     int(e["slot"]), False]
                self.tapes[mint] = Tape(mint, int(e["slot"]), e["creator"])
            elif kind == "TradeEvent":
                self.curves[mint] = [int(e["virtual_quote_reserves"]),
                                     int(e["virtual_token_reserves"]),
                                     int(e["real_quote_reserves"]),
                                     int(e["real_token_reserves"]),
                                     int(e["slot"]), False]
                tape = self.tapes.get(mint)
                if tape is None:
                    tape = Tape(mint, int(e["slot"]), e.get("creator", ""))
                    self.tapes[mint] = tape
                tape.on_trade(int(e["slot"]), bool(e["is_buy"]),
                              int(e["sol_amount"]), e["user"])
            else:  # CompleteEvent
                curve = self.curves.get(mint)
                if curve is not None:
                    curve[5] = True
                tape = self.tapes.get(mint)
                if tape is not None:
                    tape.complete = True

    # -- helpers ---------------------------------------------------------
    def free_cash(self):
        free = self.cash
        for o in self.pending.values():
            free -= self.tx_fee
            if o["side"] == "buy":
                free -= int(o["quote_lamports"])
        return free

    def committed_positions(self):
        n = len(self.positions)
        for o in self.pending.values():
            if o["side"] == "buy" and o["mint"] not in self.positions:
                n += 1
        return n

    def fresh_id(self):
        cid = "o%d" % self.next_id
        self.next_id += 1
        return cid

    def exit_state(self, mint):
        """Reserves to price an exit: the mark when present, else the tape."""
        mark = self.marks.get(mint)
        if mark is not None:
            return mark[0], mark[1]
        curve = self.curves.get(mint)
        if curve is None:
            return None
        return curve[0], curve[1]

    # -- decisions -------------------------------------------------------
    def decide(self):
        orders = []
        slot = self.slot

        # 1. Exits first, so a freed slot can be reused by an entry below.
        for mint in list(self.positions):
            if len(orders) >= self.max_orders:
                break
            if mint in self.pending_mint:
                continue
            tokens, cost = self.positions[mint]
            state = self.exit_state(mint)
            if state is None:
                continue
            vq, vt = state
            proceeds = sell_proceeds(tokens, vq, vt, self.proto_bps,
                                     self.creator_bps, self.tx_fee)
            basis = cost + self.tx_paid.get(mint, 0)
            opened = self.open_slot.get(mint)
            take_profit = proceeds * BPS >= basis * (BPS + TP_BPS)
            too_old = opened is not None and slot - opened >= MAX_HOLD
            if take_profit or too_old:
                orders.append({"side": "sell", "client_id": self.fresh_id(),
                               "mint": mint, "token_amount": str(tokens),
                               "max_slippage_bps": SLIPPAGE_BPS})
                self.n_sells += 1

        # 2. Entries: fresh coins, in first-seen order.
        # The exits above each pay a tx fee when they resolve; reserve that.
        free = self.free_cash() - len(orders) * self.tx_fee
        if len(orders) < self.max_orders and self.committed_positions() < self.max_positions:
            for mint, tape in list(self.tapes.items()):
                if len(orders) >= self.max_orders:
                    break
                if self.committed_positions() >= self.max_positions:
                    break
                age = slot - tape.create_slot
                if age < 0 or age > MAX_AGE:
                    continue
                if tape.complete or tape.dev_sold:
                    continue
                if mint in self.positions or mint in self.pending_mint:
                    continue
                if tape.dev_buy > MAX_DEV_BUY:
                    continue
                if len(tape.buyers) < MIN_BUYERS:
                    continue
                if tape.flow(slot) < 0:
                    continue
                curve = self.curves.get(mint)
                if curve is None:
                    continue
                rq = curve[2]
                if rq < MIN_RQ or rq > MAX_RQ:
                    continue
                amount = STAKE
                cap = rq * self.max_order_bps // BPS
                if cap < amount:
                    amount = cap
                if amount < MIN_BUY:
                    continue
                if free < amount + self.tx_fee:
                    continue
                orders.append({"side": "buy", "client_id": self.fresh_id(),
                               "mint": mint, "quote_lamports": str(amount),
                               "max_slippage_bps": SLIPPAGE_BPS})
                self.n_buys += 1
                free -= amount + self.tx_fee

        for o in orders:
            self.pending[o["client_id"]] = o
            self.pending_mint[o["mint"]] = o["side"]
        return orders

    def prune(self):
        """Drop launch tapes too old to ever enter again (not held, no order)."""
        cutoff = self.slot - 300
        for mint in list(self.tapes):
            tape = self.tapes[mint]
            if (tape.create_slot < cutoff and mint not in self.positions
                    and mint not in self.pending_mint):
                del self.tapes[mint]


def main():
    src = sys.stdin.buffer
    out = sys.stdout
    bot = None
    batches = 0
    while True:
        raw = src.readline(1_048_577)
        if not raw:
            print("input ended before done", file=sys.stderr)
            return 1
        if raw.endswith(b"\n"):
            raw = raw[:-1]
        if raw.endswith(b"\r"):
            raw = raw[:-1]
        if not raw.strip():
            continue
        try:
            msg = json.loads(raw.decode("utf-8"))
        except ValueError:
            print("input line is not JSON", file=sys.stderr)
            return 1
        kind = msg.get("type") if isinstance(msg, dict) else None
        if kind == "hello":
            if bot is not None:
                print("a second hello", file=sys.stderr)
                return 1
            if msg.get("protocol") != PROTOCOL:
                print("harness speaks %r" % (msg.get("protocol"),), file=sys.stderr)
                return 1
            bot = Bot(msg)
        elif kind == "batch":
            if bot is None:
                print("a batch before hello", file=sys.stderr)
                return 1
            bot.apply_batch(msg)
            orders = bot.decide()
            bot.prune()
            line = json.dumps({"type": "reply", "seq": msg["seq"], "orders": orders},
                              separators=(",", ":"), ensure_ascii=False)
            if len(line.encode("utf-8")) > 65_536:
                print("reply over 64 KiB", file=sys.stderr)
                return 1
            out.write(line + "\n")
            out.flush()
            batches += 1
        elif kind == "done":
            if bot is None:
                print("done before hello", file=sys.stderr)
                return 1
            print("done after %d batches: %d buys, %d sells, cash %d" % (
                batches, bot.n_buys, bot.n_sells, bot.cash), file=sys.stderr)
            return 0
        else:
            print("unknown message type %r" % (kind,), file=sys.stderr)
            return 1


if __name__ == "__main__":
    sys.exit(main())
