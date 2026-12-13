import os
import time
import base64
import asyncio
from typing import Optional, List
from contextlib import asynccontextmanager
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Depends, Security, Query
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from dotenv import load_dotenv
from playwright.async_api import async_playwright, Browser, Page, Playwright
from playwright_stealth import stealth_async
import httpx

load_dotenv()

API_MASTER_KEY = os.getenv("API_MASTER_KEY", "sk-change-me")
HEADLESS = os.getenv("HEADLESS", "true").lower() == "true"
TIMEOUT = int(os.getenv("TIMEOUT", "180000"))

security = HTTPBearer(auto_error=False)

class ImageRequest(BaseModel):
    prompt: str = Field(..., min_length=3, max_length=2000)
    response_format: Optional[str] = "url"

class ImageData(BaseModel):
    url: Optional[str] = None
    b64_json: Optional[str] = None

class ImageResponse(BaseModel):
    created: int
    data: List[ImageData]

class BrowserManager:
    def __init__(self):
        self.playwright: Optional[Playwright] = None
        self.browser: Optional[Browser] = None

    async def start(self):
        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(
            headless=HEADLESS,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--window-size=1400,900",
            ]
        )
        print("✅ Browser started")

    async def stop(self):
        if self.browser:
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()

    async def get_page(self) -> Page:
        context = await self.browser.new_context(
            viewport={"width": 1400, "height": 900},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            locale="en-US",
        )
        page = await context.new_page()
        await stealth_async(page)
        return page

browser_manager = BrowserManager()

@asynccontextmanager
async def lifespan(app: FastAPI):
    await browser_manager.start()
    yield
    await browser_manager.stop()

app = FastAPI(title="NoteGPT Image API", version="1.0", lifespan=lifespan)

async def verify_api_key(credentials: HTTPAuthorizationCredentials = Security(security)):
    if API_MASTER_KEY == "sk-change-me":
        return True  # agar key set nahi ki to open rakho (testing)
    if not credentials or credentials.credentials != API_MASTER_KEY:
        raise HTTPException(status_code=401, detail="Invalid API Key")
    return True

async def generate_image_notegpt(prompt: str) -> str:
    page = await browser_manager.get_page()
    try:
        await page.goto("https://notegpt.io/ai-image-generator", wait_until="domcontentloaded", timeout=60000)
        await asyncio.sleep(2)

        textarea = page.locator("textarea").first
        await textarea.wait_for(state="visible", timeout=20000)
        await textarea.click()
        await textarea.fill("")
        await textarea.type(prompt, delay=12)
        await asyncio.sleep(1)

        generate_btn = page.locator("button:has-text('Generate Image')").first
        await generate_btn.wait_for(state="visible", timeout=10000)

        for _ in range(12):
            if not await generate_btn.is_disabled():
                break
            await asyncio.sleep(0.4)

        await generate_btn.click()
        print(f"⏳ Generating: {prompt[:70]}...")

        await page.wait_for_timeout(10000)

        image_url = None
        start = time.time()

        while time.time() - start < (TIMEOUT / 1000):
            imgs = await page.locator("img").all()
            candidates = []

            for img in imgs:
                try:
                    src = await img.get_attribute("src")
                    if not src:
                        continue
                    if any(x in src.lower() for x in ["logo", "icon", "avatar", "static/", "favicon"]):
                        continue
                    if src.startswith("http") or src.startswith("data:image"):
                        box = await img.bounding_box()
                        if box and box["width"] > 250 and box["height"] > 250:
                            candidates.append((src, box["width"] * box["height"]))
                except:
                    continue

            if candidates:
                candidates.sort(key=lambda x: x[1], reverse=True)
                image_url = candidates[0][0]
                break

            await asyncio.sleep(2.5)

        if not image_url:
            raise Exception("Image not found / generation timeout")

        print(f"✅ Success: {image_url[:90]}")
        return image_url

    finally:
        await page.context.close()

# ====================== ENDPOINTS ======================

@app.get("/")
async def root():
    return {
        "message": "NoteGPT Image API is running",
        "endpoints": {
            "simple": "/generate?prompt=your prompt here",
            "openai_style": "POST /v1/images/generations"
        }
    }

@app.get("/health")
async def health():
    return {"status": "ok"}

# ✅ Simple endpoint jo tum chahte ho
@app.get("/generate")
async def generate_simple(
    prompt: str = Query(..., min_length=3, description="Image prompt"),
    format: str = Query("url", description="url or b64")
):
    try:
        prompt = unquote(prompt)
        image_url = await generate_image_notegpt(prompt)

        if format == "b64":
            async with httpx.AsyncClient(timeout=60) as client:
                resp = await client.get(image_url)
                b64 = base64.b64encode(resp.content).decode()
            return {"success": True, "b64_json": b64}

        return {
            "success": True,
            "prompt": prompt,
            "url": image_url
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# OpenAI compatible
@app.post("/v1/images/generations")
async def create_image(request: ImageRequest, authorized: bool = Depends(verify_api_key)):
    try:
        image_url = await generate_image_notegpt(request.prompt)
        data = []

        if request.response_format == "b64_json":
            async with httpx.AsyncClient(timeout=60) as client:
                resp = await client.get(image_url)
                b64 = base64.b64encode(resp.content).decode()
            data.append({"b64_json": b64})
        else:
            data.append({"url": image_url})

        return {"created": int(time.time()), "data": data}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
