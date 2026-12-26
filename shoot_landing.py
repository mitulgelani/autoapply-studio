import asyncio, sys, pathlib
from playwright.async_api import async_playwright

OUT = pathlib.Path("/tmp/landing_shot")
OUT.mkdir(exist_ok=True)

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        pg = await b.new_page(viewport={"width": 1440, "height": 1000}, device_scale_factor=1)
        await pg.goto("https://getautoapply.surge.sh/", wait_until="networkidle")
        await pg.screenshot(path=str(OUT / "hero.png"))
        await pg.screenshot(path=str(OUT / "full.png"), full_page=True)
        h = await pg.evaluate("document.body.scrollHeight")
        print("height", h)
        await b.close()

asyncio.run(main())
