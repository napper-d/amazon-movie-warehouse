"""Primary Prime Video detail identity from saved HTML; no JavaScript execution."""
import json
import re
from urllib.parse import urlsplit

CLASSIFIER_VERSION = "prime-video-v4"


def primary_video_identity(selector):
    """Return primary identity only when detail routing, title and canonical agree structurally.

    Never searches recommendation objects or executes inline JavaScript.
    The caller still rejects restricted/error responses and identity conflicts.
    """
    scripts = selector.xpath('//script[@id="dv-web-page-hydration-data" and @type="application/json"]/text()').getall()
    canonicals = selector.xpath('//link[@rel="canonical"]/@href').getall()
    if len(scripts) != 1 or len(canonicals) != 1:
        return None
    try:
        data = json.loads(scripts[0])
        init = data["init"]
        body = init["preparations"]["body"]
        state = body["atf"]["state"]
        primary = state["pageTitleId"]
        title = state["detail"]["headerDetail"][primary]["title"]
        canonical = urlsplit(canonicals[0])
        path_asin = re.fullmatch(r"/gp/video/detail/([A-Z0-9]{10})/?", canonical.path, re.I)
        if (not isinstance(primary, str) or not re.fullmatch(r"[A-Z0-9]{10}", primary)
                or not isinstance(title, str) or not title.strip()
                or body["routingType"] != "VOD_DP"
                or canonical.scheme != "https" or canonical.hostname != "www.amazon.com"
                or not path_asin or init["path"] != "/detail/" + primary):
            return None
        normalize = lambda s: " ".join(s.split())
        headings = selector.xpath('//h1').xpath('string(.)').getall()
        title_art = selector.xpath('//h1[@data-testid="title-art"]//img/@alt').getall()
        title_locator = "//h1"
        if not any(normalize(h) == normalize(title) for h in headings):
            if not any(normalize(alt) == normalize(title) for alt in title_art):
                return None
            title_locator = '//h1[@data-testid="title-art"]//img/@alt'
        locators = [
            {"json_path": "$.init.preparations.body.atf.state.pageTitleId", "values": [primary]},
            {"xpath": '//link[@rel="canonical"]/@href', "values": [path_asin.group(1).upper()]},
            {"xpath": title_locator, "matches_primary_header_title": True},
        ]
        observed = {primary, path_asin.group(1).upper()}
        for part in ("atf", "btf"):
            section = body.get(part)
            if section is None:
                continue
            context = section["state"]
            for suffix, container in (("pageTitleId", context), ("pageContext.pageTitleId", context.get("pageContext", {}))):
                value = container.get("pageTitleId")
                if value is None:
                    continue
                if not isinstance(value, str) or not re.fullmatch(r"[A-Z0-9]{10}", value):
                    return None
                observed.add(value)
                locators.append({"json_path": f"$.init.preparations.body.{part}.state.{suffix}", "values": [value]})
        return {"observed_asins": sorted(observed), "locators": locators, "template": "prime_video_detail"}
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
