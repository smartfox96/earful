"""A drive-through worker, as an application would write it. Nothing here knows of Earful:
it reads its menu over HTTP at startup, and its agent needs the order to be built."""

from dataclasses import dataclass, field

import aiohttp
import livekit.agents as lk

MENU_URL = "https://menu.example/v1/menu"


class Kitchen:
    """The kitchen's own client, which holds a connection the test cannot open."""

    async def send(self, items: list[str], *, idempotency_key: str) -> str:
        raise RuntimeError("no connection to the kitchen")


@dataclass
class Order:
    menu: list[str]
    kitchen: Kitchen
    items: list[str] = field(default_factory=list)


class DriveThruAgent(lk.Agent):
    def __init__(self, userdata: Order) -> None:
        super().__init__(instructions=f"You take orders. The menu: {', '.join(userdata.menu)}.")
        self._order = userdata

    @lk.function_tool
    async def place_order(self, item: str) -> str:
        """Send the order to the kitchen.

        Args:
            item: An item on the menu
        """
        self._order.items.append(item)
        ticket = await self._order.kitchen.send(
            self._order.items, idempotency_key=f"order-{'-'.join(self._order.items)}"
        )
        return f"Sent. Ticket {ticket}."


async def entrypoint(ctx: lk.JobContext) -> None:
    await ctx.connect()
    async with aiohttp.ClientSession() as http, http.get(MENU_URL) as response:
        menu = (await response.json())["items"]
    session: lk.AgentSession[Order] = lk.AgentSession(
        stt="deepgram/nova-3", llm="openai/gpt-4o-mini", tts="cartesia/sonic-2"
    )
    order = Order(menu=menu, kitchen=Kitchen())
    await session.start(agent=DriveThruAgent(userdata=order), room=ctx.room)
