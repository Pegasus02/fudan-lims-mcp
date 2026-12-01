"""Known deployments. Credentials and reservation IDs are scoped to a site."""
from dataclasses import dataclass
import os
import threading
import time


# Kept outside the hot-reloaded client module; applies across tools and clients.
_request_times = {}
_request_lock = threading.Lock()

PUBLIC_POLYMER_BASE = 'http://www.polymerpicc.fudan.edu.cn/lims'
# Campus-internal address via the Mac mini subnet route (no exit node).
DEFAULT_POLYMER_BASE = 'http://10.158.166.2/lims'
DEFAULT_POLYMER_PROXY = 'http://127.0.0.1:1056'
POLYMER_PUBLIC_HOSTS = ('www.polymerpicc.fudan.edu.cn', 'polymerpicc.fudan.edu.cn')


def pace_request(site):
    if not site.request_interval:
        return
    with _request_lock:
        delay = site.request_interval - (time.monotonic() - _request_times.get(site.key, 0))
        if delay > 0:
            time.sleep(delay)
        _request_times[site.key] = time.monotonic()


@dataclass(frozen=True)
class Site:
    key: str
    name: str
    base_url: str
    session_cookie: str
    cookie_file: str
    use_proxy: bool = True
    request_interval: float = 0.0
    # Explicit proxy URL (e.g. http://127.0.0.1:1056). Empty means honor env
    # proxies when use_proxy is True, or disable them when use_proxy is False.
    proxy: str = ''


def _polymer_site():
    base = os.environ.get('LIMS_POLYMER_BASE_URL', DEFAULT_POLYMER_BASE).strip().rstrip('/')
    if 'LIMS_POLYMER_PROXY' in os.environ:
        proxy = os.environ['LIMS_POLYMER_PROXY'].strip()
    else:
        proxy = DEFAULT_POLYMER_PROXY
    return Site(
        'polymer', '复旦大学高分子科学系', base,
        'session_lims2_cf-lite_fudan_gao', 'lims_polymer_cookie.txt',
        bool(proxy), 0.4, proxy,
    )


SITES = {
    'nanofab': Site('nanofab', '复旦微纳加工平台', 'https://nanofab.fudan.edu.cn/lims',
                    'session_lims2_cf-lite_fudanphys', 'lims_cookie.txt', False),
    'polymer': Site('polymer', '复旦大学高分子科学系', PUBLIC_POLYMER_BASE,
                   'session_lims2_cf-lite_fudan_gao', 'lims_polymer_cookie.txt', False, 0.4),
}


def get_site(key):
    if key not in SITES:
        raise ValueError('未知站点，请使用 nanofab 或 polymer')
    if key == 'polymer':
        return _polymer_site()
    return SITES[key]
