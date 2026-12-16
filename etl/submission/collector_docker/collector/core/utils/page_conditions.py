"""Known non-product templates and narrowly bounded Continue form recognition."""
import hashlib
import json
from urllib.parse import urljoin, urlsplit

from parsel import Selector

VERSION = 'page-conditions-v1'


def checkpoint_marker(tree, url=''):
    forms = tree.xpath("//form[contains(@action,'/checkpoint/validate')]")
    if not forms and urlsplit(url).path != '/checkpoint/continue':
        return False
    words = ' '.join(tree.xpath('//body//text()[not(ancestor::script) and not(ancestor::style)]').getall()).lower()
    return ('continue shopping' in words and
            (bool(forms) or urlsplit(url).path == '/checkpoint/continue'))


def region_unavailable(tree):
    title = ' '.join(tree.css('title::text').getall()).strip().lower()
    if title != 'prime video':
        return False
    words = ' '.join(' '.join(tree.xpath(
        '//body//text()[not(ancestor::script) and not(ancestor::style) and not(ancestor::noscript)]'
    ).getall()).split()).lower()
    return (title == 'prime video' and 'service area restriction' in words
            and 'unable to offer our service' in words and 'country or region' in words)


def continue_form(body, url, status):
    if status != 200:
        return None
    tree = Selector(body=body, type='html')
    candidates = []
    for index, form in enumerate(tree.css('form')):
        action = urljoin(url, form.attrib.get('action', ''))
        parsed, source = urlsplit(action), urlsplit(url)
        if (parsed.scheme not in ('http', 'https') or parsed.scheme != source.scheme
                or parsed.netloc != source.netloc or parsed.query or parsed.fragment
                or parsed.path not in ('/errors_page/validateCaptcha', '/checkpoint/validate')):
            continue
        checkpoint = parsed.path == '/checkpoint/validate'
        if checkpoint:
            if form.attrib.get('id') != 'checkpointForm' or form.attrib.get('method', '').lower() != 'post':
                continue
            if len(form.css('input[name="token"][type="hidden"]')) != 1:
                continue
        elif len(tree.css('form')) != 1 or tree.css('img, #captchacharacters, input[type=password]'):
            continue
        fields, buttons = form.css('input'), form.css('button')
        if (form.attrib.get('onsubmit') or form.attrib.get('onclick') or form.attrib.get('target')
                or form.css('textarea, select, img, iframe')
                or any(f.attrib.get('type', 'text').lower() != 'hidden' for f in fields)
                or len(buttons) != 1):
            continue
        button = buttons[0]
        if (button.attrib.get('type', 'submit').lower() != 'submit'
                or any(k in button.attrib for k in ('onclick', 'formaction', 'formmethod', 'formtarget', 'form'))
                or ' '.join(' '.join(button.xpath('.//text()').getall()).split()).lower() != 'continue shopping'):
            continue
        fingerprint = hashlib.sha256(json.dumps({'action': action, 'form': form.get()},
                                                sort_keys=True).encode()).hexdigest()
        candidates.append({'action_url': action, 'action_path': parsed.path, 'form_index': index,
                           'template': 'checkpoint' if checkpoint else 'legacy', 'fingerprint': fingerprint})
    return candidates[0] if len(candidates) == 1 else None
