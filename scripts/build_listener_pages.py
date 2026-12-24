"""Write the listener pages for janetlee.me/passage/<code>/.

They are the same page the engine serves at /listen/<language>, rendered
ahead of time with the cloud as the place to fetch text and voices from, so
listeners only ever see janetlee.me. Re-run after changing listen.html,
the languages or their wording:

    python scripts/build_listener_pages.py ../janetcl.github.io/passage
"""

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from app import server  # noqa: E402

CLOUD = "https://janetcl--passage-front.us-east.modal.run"


def build(site_dir):
    site_dir = Path(site_dir)
    codes = {**config.TARGET_LANGS, **{n: d[2] for n, d in config.DERIVED_LANGS.items()}}
    offered = list(codes)
    voiced = [name for name in offered if name in config.KOKORO_VOICES or name in config.MELO_VOICES]
    link_for = {name: f"/passage/{codes[name]}/" for name in offered}
    static = site_dir / "static"
    shutil.copytree(Path(server.app.root_path) / "static", static, dirs_exist_ok=True)
    with server.app.test_request_context():
        for name in offered:
            html = server.render_listen_page(name, offered, voiced, api_base=CLOUD,
                                             static_base="/passage/static", home_url="/passage/",
                                             link_for=link_for)
            out = site_dir / codes[name] / "index.html"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(html, encoding="utf-8")
            print("wrote", out)


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else "../janetcl.github.io/passage")
