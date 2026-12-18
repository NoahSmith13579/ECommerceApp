"""Chat with the support agent against a running shop and a real model, as a fresh demo customer.

Start the shop with the eval endpoint on (PowerShell, from the repo root):
    $env:Eval__Enabled="true"; $env:Eval__ApiKey="local-smoke"
    dotnet run --project ShoppingApp --urls http://localhost:5099
then, from agent/ (needs model credentials: `ant auth login` or ANTHROPIC_API_KEY):
    .venv/Scripts/python scripts/chat_live.py                       # interactive
    .venv/Scripts/python scripts/chat_live.py "Where is my camera?" "yes"   # scripted messages

Write {situation} in a message to insert that seeded order's number, e.g. "cancel order {processing}".
SHOP_URL and EVAL_KEY override the defaults; SUPPORT_AGENT_* settings apply (models, guard, cache...).
Traces go to agent/traces/. Each turn prints its route, outcome, tokens and cost.
"""

import asyncio
import sys
from datetime import UTC, datetime

import httpx
from smoke_live import BASE, EVAL_KEY, wait_for_shop

from support_agent.app import build_llm
from support_agent.config import Settings
from support_agent.conversation import ConversationStore
from support_agent.orchestrator import SupportAgent, TurnResult
from support_agent.shop_client import ShopClient
from support_agent.tracing import JsonlTraceSink, NullTraceSink


def show(result: TurnResult) -> None:
    totals = result.trace.totals
    print(f"\nagent> {result.reply}")
    meta = f"[{result.route} | {result.outcome} | {totals.llm_calls} LLM calls, {totals.tool_calls} tools"
    meta += f" | {totals.usage.input_tokens} in / {totals.usage.output_tokens} out tokens | ${totals.cost_usd:.5f}]"
    print(meta)
    if result.pending_action:
        print(f"  awaiting confirmation: {result.pending_action['summary']}")
    if result.escalation:
        print(f"  escalated: ticket #{result.escalation['id']}")


async def main(messages: list[str]) -> None:
    settings = Settings()
    async with httpx.AsyncClient(base_url=BASE) as http:
        await wait_for_shop(http)
        reset = await http.post(
            "/api/eval/reset", headers={"X-Eval-Key": EVAL_KEY}, timeout=30
        )
    reset.raise_for_status()
    world = reset.json()
    orders: dict[str, int] = world["orders"]
    print(
        "Seeded orders:",
        ", ".join(f"{name}=#{order_id}" for name, order_id in sorted(orders.items())),
    )

    sink = JsonlTraceSink(settings.trace_dir) if settings.trace_dir else NullTraceSink()
    agent = SupportAgent(build_llm(settings), settings, sink=sink)
    conversation = ConversationStore(lambda: datetime.now(UTC)).create(world["userId"])
    total = 0.0
    async with ShopClient(BASE, world["token"], retry=settings.retry) as shop:
        while True:
            if messages:
                text = messages.pop(0)
                print(f"\nyou> {text}")
            elif len(sys.argv) > 1:
                break
            else:
                try:
                    text = input("\nyou> ").strip()
                except EOFError:
                    break
                if not text or text in ("quit", "exit"):
                    break
            result = await agent.handle_message(
                conversation, shop, text.format(**orders)
            )
            total += result.trace.totals.cost_usd
            show(result)
    print(f"\nTotal cost: ${total:.5f}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
