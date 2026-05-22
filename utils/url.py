from urllib.parse import urlparse


def is_supported_url(url: str, supported_domains: tuple[str, ...]) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not parsed.scheme.startswith("http") or not host:
        return False
    return any(host == domain or host.endswith(f".{domain}") for domain in supported_domains)
