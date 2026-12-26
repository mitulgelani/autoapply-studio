"""Starting points for the platform picker. Not adapters: a name, URLs and allowed hosts."""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote_plus, urlparse


@dataclass(frozen=True)
class Portal:
    id: str
    name: str
    home_url: str
    hosts: tuple[str, ...]  # each entry also covers its subdomains
    # Where "Learn" starts. Only a convenience: the user can go anywhere from there, and the
    # adapter's search URL is derived from the page the user ends up on.
    jobs_url: str = ""
    email_signin: bool = False  # offers a password or a code by email, next to Google

    def start_url(self, query: str, location: str = "") -> str:
        return (self.jobs_url or self.home_url).replace("{query}", quote_plus(query)) \
            .replace("{location}", quote_plus(location))


PORTALS: dict[str, Portal] = {p.id: p for p in (
    Portal("wellfound", "Wellfound", "https://wellfound.com/", ("wellfound.com",),
           "https://wellfound.com/jobs", email_signin=True),
    Portal("indeed", "Indeed", "https://www.indeed.com/", ("indeed.com",),
           "https://www.indeed.com/jobs?q={query}&l={location}", email_signin=True),
    Portal("linkedin", "LinkedIn", "https://www.linkedin.com/", ("linkedin.com",),
           "https://www.linkedin.com/jobs/search/?keywords={query}&location={location}"),
    Portal("uplers", "Uplers", "https://www.uplers.com/", ("uplers.com",)),
    Portal("bayt", "Bayt", "https://www.bayt.com/", ("bayt.com",)),
    Portal("naukri", "Naukri", "https://www.naukri.com/", ("naukri.com",), email_signin=True),
)}


def custom_portal(url: str, name: str = "") -> Portal:
    """A platform the user typed in. Only its own host (and subdomains) is ever allowed."""
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    local = host in {"localhost", "127.0.0.1"}
    if not re.fullmatch(r"[a-z0-9.-]+", host) or ("." not in host and not local) \
            or parsed.username is not None:
        raise ValueError(f"not a usable web address: {url!r}")
    if parsed.scheme != "https" and not (local and parsed.scheme == "http"):
        raise ValueError("the address must start with https://")
    host = host.removeprefix("www.")
    ident = "custom-" + re.sub(r"[^a-z0-9]+", "-", host).strip("-")[:32]
    return Portal(ident, name.strip() or host, url, (host,), url)


def host_allowed(url: str, hosts: tuple[str, ...] | list[str]) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme in {"http", "https"} and any(
        host == h.lower() or host.endswith("." + h.lower()) for h in hosts)
