import asyncio
import pathlib

try:
    from dotenv import load_dotenv
    load_dotenv(pathlib.Path(__file__).parent / ".env")
except ImportError:
    pass

from examples.auto_mode import input_with_fallback

from .manager import ResearchManager


async def main() -> None:
    query = input_with_fallback(
        "What would you like to research? ",
        "Impact of electric vehicles on the grid.",
    )
    await ResearchManager().run(query)


if __name__ == "__main__":
    asyncio.run(main())
