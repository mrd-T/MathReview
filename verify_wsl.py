"""Run against the local demo server only. Recreates sample charts."""
import os
import tempfile
from pathlib import Path

from gradio_client import Client
from PIL import Image
from utils.pdf_loader import to_image_paths

with tempfile.TemporaryDirectory() as tmp:
    pdf = Path(tmp) / "sample.pdf"
    page = Image.new("RGB", (120, 180), "white")
    page.save(pdf, save_all=True, append_images=[page])
    pages = to_image_paths(pdf, tmp)
    assert len(pages) == 2 and all(p.suffix == ".png" for p in pages)
    print("PDF -> 2 PNG OK")

client = Client("http://127.0.0.1:" + os.getenv("ZHUPI_GRADIO_PORT", "7862"), download_files=False)
suites = sorted(p for p in Path("测试集").iterdir() if p.is_dir())
assert len(suites) == 4
for folder in suites:
    result = client.predict(folder.name, api_name="/run_sample")
    totals = [row[1] for row in result[0]["data"]]
    rates = [row[2] for row in client.predict(api_name="/summarize")["data"]]
    assert totals == [f"{v} / 100" for v in [100, 100, 80, 40, 0]], totals
    assert rates == [f"{v}.0%" for v in [60, 80, 40, 60, 80]], rates
    print(folder.name, totals, rates)
