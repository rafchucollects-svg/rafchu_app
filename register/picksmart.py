"""Store-side writer for the 250 × 122 black/white/red PickSmart e-paper tag."""
import asyncio
import json
from pathlib import Path
import re
import subprocess
import sys

from brand_settings import env


SCREEN_SIZE = (250, 122)
WRITE_TIMEOUT = 60


def normalize_tag_id(raw):
    """Return the eight hex digits printed on the side of the supported label."""
    value = raw.strip().upper() if isinstance(raw, str) and raw.isascii() else ''
    if re.fullmatch(r'FF:FF(?::[0-9A-F]{2}){4}', value):
        return value[6:].replace(':', '')
    match = re.fullmatch(r'(?:NEMR)?([0-9A-F]{8})', value)
    if match:
        return match.group(1)
    raise ValueError('Scan the 8-character PickSmart tag barcode, such as A1B2C3D4.')


def _font(size, bold=False):
    from PIL import ImageFont

    names = ('DejaVuSans-Bold.ttf', 'Arial Bold.ttf', 'arialbd.ttf') if bold else (
        'DejaVuSans.ttf', 'Arial.ttf', 'arial.ttf')
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def render_card(card):
    """Render display-ready strings; a released slot is a solid white screen."""
    from PIL import Image, ImageDraw

    image = Image.new('1', SCREEN_SIZE, 1)
    if card is None:
        return image
    draw = ImageDraw.Draw(image)
    width = image.width - 12
    price = str(card['price']).strip()
    if not price or len(price) > 48:
        raise ValueError('The display price must be a short, nonempty amount.')
    for size in range(54, 9, -2):
        font = _font(size, bold=True)
        if draw.textlength(price, font=font) <= width:
            break
    else:
        raise ValueError('The complete price will not fit on the tag.')
    draw.text((6, 7), price, font=font, fill=0, anchor='lt')

    for key, y, size in (('name', 69, 20), ('detail', 98, 15)):
        value = ' '.join(str(card.get(key) or '').split())[:256]
        font = _font(size)
        if draw.textlength(value, font=font) > width:
            while value and draw.textlength(value + '…', font=font) > width:
                value = value[:-1]
            value = value.rstrip() + '…'
        draw.text((6, y), value, font=font, fill=0, anchor='lt')
    return image


async def _transfer(tag_id, card):
    from bleak import BleakScanner
    from gicisky_tag.encoder import encode_image
    from gicisky_tag.writer import send_data_to_screen

    encoded = encode_image(render_card(card))
    if sys.platform == 'darwin':
        # CoreBluetooth conceals hardware addresses. The tag advertises its
        # printed ID in its local name after the boot advertisement finishes.
        name = 'NEMR' + tag_id

        def is_target(device, advertisement):
            advertised = advertisement.local_name or device.name or ''
            return advertised.upper() == name and 0x5053 in advertisement.manufacturer_data

        target = await BleakScanner.find_device_by_filter(is_target, timeout=12)
        if target is None:
            raise RuntimeError(f'PickSmart tag {tag_id} was not found. Check the barcode, range and battery.')
    else:
        target = 'FF:FF:' + ':'.join(tag_id[n:n + 2] for n in range(0, 8, 2))
    # The writer finishes only after the label sends its completion notification.
    await send_data_to_screen(target, encoded)


def write_tag(tag_id, card):
    """Send one queued job to its exact tag, using the optional driver environment."""
    tag_id = normalize_tag_id(tag_id)
    python = env('PICKSMART_PYTHON') or sys.executable
    try:
        result = subprocess.run(
            [python, str(Path(__file__).resolve()), '--write', tag_id],
            input=json.dumps(card), text=True, capture_output=True, timeout=WRITE_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f'Bluetooth timed out waiting for tag {tag_id}.') from exc
    except OSError as exc:
        raise RuntimeError('Cannot start the PickSmart Python interpreter. Check RAFCHU_REGISTER_PICKSMART_PYTHON.') from exc
    if result.returncode:
        lines = result.stderr.strip().splitlines()
        detail = lines[-1][:280] if lines else f'writer exited with status {result.returncode}'
        raise RuntimeError(f'Tag {tag_id}: {detail}')


if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] != '--write':
        sys.exit('Usage: picksmart.py --write TAG_ID (card JSON or null on stdin)')
    try:
        tag = normalize_tag_id(sys.argv[2])
        card_data = json.load(sys.stdin)
        asyncio.run(asyncio.wait_for(_transfer(tag, card_data), timeout=50))
    except ImportError as exc:
        sys.exit(f'Install requirements-picksmart.txt into the writer environment ({exc}).')
    except asyncio.TimeoutError:
        sys.exit('Timed out waiting for the tag to acknowledge the Bluetooth update.')
    except Exception as exc:
        sys.exit(str(exc) or type(exc).__name__)
