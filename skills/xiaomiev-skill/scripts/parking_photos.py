"""Read Xiaomi parking galleries and export verified images to local media files."""

from base64 import b64encode
from hashlib import new as digest
from hmac import compare_digest
from http.client import HTTPSConnection, HTTPException
from html import escape
from pathlib import Path
import os
import re
from tempfile import mkdtemp
from time import time
from urllib.parse import urlsplit

from assistant_cards import obj

IMAGE_HOST = 'cnbj1.fds.api.xiaomi.com'
FALLBACK = '小米助手返回了停车照片。'
UNAVAILABLE = '停车照片暂时无法显示。'


def gallery_items(ui, elements, press):
    gallery = obj(elements['S1_imageGalleryRoot'].get('props'))
    row = obj(elements['S1_photoRow'].get('props'))
    sources = [gallery.get('items'), gallery.get('data'), obj(press.get('params')).get('items'),
               row.get('items'), row.get('data')]
    refs = set()
    for source in sources:
        value = obj(source).get('$state')
        if isinstance(value, str) and (match := re.fullmatch(r'/([A-Za-z0-9_-]{1,64})/([a-z_]+)', value)):
            refs.add(match.groups())
    state = obj(ui.get('state'))
    if len(refs) == 1:
        slot, field = next(iter(refs))
        return obj(state.get(slot)).get(field)
    if not refs:
        candidates = [slot['items'] for slot in state.values() if isinstance(obj(slot).get('items'), list)]
        if len(candidates) == 1:
            return candidates[0]
    return None


def extract_parking_card(reply):
    ui = obj(reply.get('ui_payload'))
    elements = obj(ui.get('elements'))
    names = ('S1_imageGalleryRoot', 'S1_photoRow', 'S1_photoCell', 'S1_photoImg', 'S1_photoLabel')
    if not all(isinstance(elements.get(name), dict) for name in names):
        return None
    cell, image, label = (elements[name] for name in names[2:])
    press = obj(obj(cell.get('on')).get('press'))
    binding = obj(obj(image.get('props')).get('encryptedResource'))
    if press.get('action') != 'parking_img_preview' or binding.get('$item') != 'encryptedResource':
        return None
    text = reply.get('text')
    if text is not None and not isinstance(text, str):
        return None
    items = gallery_items(ui, elements, press)
    label_binding = obj(obj(label.get('props')).get('text')).get('$item')
    photos = []
    if isinstance(items, list):
        for index, item in enumerate(map(obj, items), 1):
            resource = obj(item.get('encryptedResource'))
            caption = item.get('label')
            if not isinstance(caption, str) and isinstance(label_binding, str):
                caption = item.get(label_binding)
            photos.append((index, caption, resource))
    return text or FALLBACK, photos


def download(resource, size):
    url = resource.get('url')
    if not isinstance(url, str) or re.search(r'[\x00-\x20\x7f]', url):
        raise ValueError('invalid image URL')
    parts = urlsplit(url)
    if parts.scheme != 'https' or parts.netloc != IMAGE_HOST or not parts.path.startswith('/') or parts.fragment:
        raise ValueError('unexpected image origin')
    target = parts.path + ('?' + parts.query if parts.query else '')
    connection = HTTPSConnection(IMAGE_HOST, timeout=10)
    try:
        connection.request('GET', target, headers={'Accept': 'application/octet-stream'})
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError('image download rejected')
            return response.read((size // 16 + 1) * 16 + 1)
    finally:
        connection.close()


def image_format(data):
    if data.startswith(b'\xff\xd8\xff'):
        return 'jpeg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'webp'
    if data.startswith((b'GIF87a', b'GIF89a')):
        return 'gif'
    raise ValueError('unsupported image')


def resource_metadata(resource):
    size = resource.get('origin_file_size')
    value = resource.get('origin_hash')
    key = resource.get('secret_key')
    if (resource.get('type') not in ('Image', 'encrypted') or type(size) is not int or size <= 0
            or not isinstance(value, str) or not isinstance(key, str) or len(key) not in (16, 24, 32)
            or not re.fullmatch(r'[!-~]+', key)):
        raise ValueError('invalid image metadata')
    value = value.strip().lower()
    prefix, separator, expected = value.rpartition(':')
    algo = {32: 'md5', 40: 'sha1', 64: 'sha256'}.get(len(expected))
    if not algo or not re.fullmatch(r'[0-9a-f]+', expected) or (separator and prefix not in (algo, algo.replace('sha', 'sha-'))):
        raise ValueError('invalid image digest')
    return key.encode('ascii'), size, algo, expected


def decode_image(ciphertext, metadata):
    # Import only for parking photos. Bind, profile, mileage and other replies use the standard library.
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import unpad

    key, size, algo, expected = metadata
    if not ciphertext or len(ciphertext) != (size // AES.block_size + 1) * AES.block_size or len(ciphertext) % AES.block_size:
        raise ValueError('invalid image ciphertext')
    plain = unpad(AES.new(key, AES.MODE_ECB).decrypt(ciphertext), AES.block_size)
    if len(plain) != size or not compare_digest(digest(algo, plain, usedforsecurity=False).hexdigest(), expected):
        raise ValueError('image integrity check failed')
    return plain, image_format(plain)


def private_directory(parent):
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Remove only the expired files created by this exporter, leaving current replies readable.
    cutoff = time() - 24 * 60 * 60
    for directory in parent.iterdir():
        if not directory.name.startswith('parking-') or directory.is_symlink() or not directory.is_dir():
            continue
        try:
            if directory.stat().st_mtime < cutoff:
                for file in directory.iterdir():
                    if re.fullmatch(r'parking-\d+\.(?:jpeg|png|webp|gif)|parking\.html', file.name):
                        file.unlink(missing_ok=True)
                directory.rmdir()
        except OSError:
            continue
    return Path(mkdtemp(prefix='parking-', dir=parent))


def write_private(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
        stream.write(data)


def parking_reply(cards, text, secrets, output, visual_root=None):
    card_text = cards[0][0]
    photos = [(caption, resource) for _, items in cards for _, caption, resource in items]
    private = {value for _, resource in photos for key, value in resource.items()
               if key in ('url', 'secret_key') and isinstance(value, str) and value}
    secrets = secrets | private
    body = text or card_text
    if any(secret and secret in body for secret in secrets):
        body = FALLBACK
    result = {'text': body, 'appOnlyContent': True}
    directory = None
    images = []
    visual_images = []
    for index, (caption, resource) in enumerate(photos, 1):
        try:
            metadata = resource_metadata(resource)
            plain, fmt = decode_image(download(resource, metadata[1]), metadata)
            if directory is None:
                directory = private_directory(output)
            file = directory / f'parking-{index}.{fmt}'
            write_private(file, plain)
        except ImportError:
            result['text'] += '\n\n无法加载停车照片的解密依赖。请在运行本技能的 Python 环境中安装 pycryptodome 后重试。'
            return result
        except (HTTPException, OSError, ValueError):
            continue
        if (not isinstance(caption, str) or not caption.strip()
                or any(secret and secret in caption for secret in secrets)):
            caption = f'停车照片 {index}'
        images.append({'label': caption, 'path': str(file), 'mimeType': f'image/{fmt}'})
        if visual_root:
            data = b64encode(plain).decode('ascii')
            visual_images.append(f'<figure><img alt="{escape(caption)}" src="data:image/{fmt};base64,{data}"><figcaption>{escape(caption)}</figcaption></figure>')
    if not images:
        result['text'] += '\n\n' + UNAVAILABLE
        return result
    if len(images) < len(photos):
        result['text'] += f'\n\n已显示 {len(images)} 张停车照片，另有 {len(photos) - len(images)} 张暂时无法显示。'
    result['photos'] = images
    result['appOnlyContent'] = len(images) < len(photos)
    if visual_images and visual_root and visual_root.is_absolute() and visual_root.is_dir():
        try:
            visual_dir = private_directory(visual_root / '.xiaomiev')
            visual = visual_dir / 'parking.html'
            html = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>停车照片</title>'
                    '<style>body{margin:0;font:14px system-ui;color:#ddd;background:#181818}'
                    'main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(260px,100%),1fr));gap:12px;padding:12px}'
                    'figure{margin:0}img{display:block;width:100%;border-radius:6px}figcaption{padding:6px}</style>'
                    '<main>' + ''.join(visual_images) + '</main></html>')
            write_private(visual, html.encode())
            result['orcaVisual'] = str(visual)
        except OSError:
            pass
    return result
