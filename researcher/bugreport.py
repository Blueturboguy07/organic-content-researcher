"""Report a Bug: the button on both pages (publik-report.js) and the call to publik for the page of this server."""
import os, urllib.error, urllib.request
from . import publik

URL = f"{publik.ORIGIN}/api/report"
LIMIT = 5_000_000  # 3 screenshots and the text

# The page from this server sends through it, so the publik key stays out of the page.
# The Hot now page that is opened from disk has no server: it sends to publik itself.
START = """
const bugSeen=[];
window.bugPage=name=>{bugSeen.push(name);if(bugSeen.length>8)bugSeen.shift()};
PublikReport.mount({app:'Organic content researcher',version:'__VERSION__',target:'#bug',pages:()=>bugSeen,
 colors:{bg:'var(--bg)',surface:'var(--line)',text:'var(--ink)',muted:'var(--mut)',line:'var(--line)'},
 ...(location.protocol==='file:'?{}:{signedIn:true,send:r=>fetch('/publik-report',{method:'POST',headers:{'x-ocr':'1'},body:PublikReport.form(r)}).then(a=>a.json())})});
"""


def script():
    """The two scripts, inline: the Hot now page must also work as a file on disk."""
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "publik-report.js"), encoding="utf8") as f:
        return f"<script>{f.read()}</script><script>{START.replace('__VERSION__', publik.APP_VERSION)}</script>"


def forward(body, content_type):
    """Passes one report to publik. The answer of publik, as it is."""
    key = (publik.read_credential() or {}).get("key")
    headers = {"Content-Type": content_type, "User-Agent": "publik-report", **({"Authorization": f"Bearer {key}"} if key else {})}
    try:
        with urllib.request.urlopen(urllib.request.Request(URL, body, headers), timeout=60) as answer:
            return answer.read()
    except urllib.error.HTTPError as error:
        return error.read()
    except OSError:
        return b'{"ok": false}'
