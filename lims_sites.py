"""Known deployments. Credentials and reservation IDs are scoped to a site."""
from dataclasses import dataclass
import threading
import time


# Kept outside the hot-reloaded client module; applies across tools and clients.
_request_times = {}
_request_lock = threading.Lock()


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


SITES = {
    'nanofab': Site('nanofab', '复旦微纳加工平台', 'https://nanofab.fudan.edu.cn/lims',
                    'session_lims2_cf-lite_fudanphys', 'lims_cookie.txt'),
    'polymer': Site('polymer', '复旦大学高分子科学系', 'http://www.polymerpicc.fudan.edu.cn/lims',
                   'session_lims2_cf-lite_fudan_gao', 'lims_polymer_cookie.txt', False, 0.4),
}


def get_site(key):
    if key not in SITES:
        raise ValueError('未知站点，请使用 nanofab 或 polymer')
    return SITES[key]
