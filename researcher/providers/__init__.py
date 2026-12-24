"""Paid social search providers."""
import os
from .. import account


class SearchProvider:
    name = ""
    platforms = ()

    def max_cost_micros(self, platform, limit) -> int:
        raise NotImplementedError

    def search(self, platform, tag, limit):
        raise NotImplementedError

    def __repr__(self):
        return f"<{self.name}>"


def _publik_key(env):
    if env is None:
        return account.publik_key()
    if "PUBLIK_API_KEY" in env:
        return (env.get("PUBLIK_API_KEY") or "").strip() or None
    return account.publik_key()


def get_provider(env=None):
    from .apify import ApifyProvider
    from .publik import PublikProvider

    e = os.environ if env is None else env
    choice = (e.get("SEARCH_PROVIDER") or "").strip().lower()
    if choice and choice not in ("publik", "apify", "none"):
        raise ValueError(f"unknown SEARCH_PROVIDER: {choice!r}")
    if choice == "none":
        return None
    apify_tok = (e.get("APIFY_TOKEN") or "").strip() or (e.get("SEARCH_API_KEY") or "").strip()
    if choice == "apify":
        if not apify_tok:
            raise RuntimeError("SEARCH_PROVIDER=apify requires APIFY_TOKEN or SEARCH_API_KEY")
        return ApifyProvider(apify_tok)
    if choice == "publik":
        pkey = _publik_key(env)
        if not pkey:
            raise RuntimeError("SEARCH_PROVIDER=publik requires PUBLIK_API_KEY or a publik sign-in")
        return PublikProvider(pkey)
    if apify_tok:
        return ApifyProvider(apify_tok)
    pkey = _publik_key(env)
    if pkey:
        return PublikProvider(pkey)
    return None
