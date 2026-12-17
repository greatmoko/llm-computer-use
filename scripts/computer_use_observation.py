"""Small visual observations built from unannotated desktop frames."""
import io
import math

from PIL import Image, ImageChops

from screenshot_capture import capture_desktop, crop_image


def frame(region=None):
    image, info = capture_desktop(include_data=False)
    left, top = info["left"], info["top"]
    if region is not None:
        x, y, width, height = region
        image = crop_image(image, [x - left, y - top, x + width - left, y + height - top])
        left, top = x, y
    return image, left, top


def encode(image, left, top):
    original_width, original_height = image.size
    image.thumbnail((1000, 1000), Image.Resampling.LANCZOS)
    output = io.BytesIO()
    image.convert("RGB").save(output, "JPEG", quality=85, subsampling=0)
    return {"left": left, "top": top, "width": original_width, "height": original_height,
            "imageWidth": image.width, "imageHeight": image.height, "mimeType": "image/jpeg", "jpeg": output.getvalue()}


def local_image(snapshot, point=None, size=(640, 420)):
    image, left, top = snapshot
    width, height = min(image.width, size[0]), min(image.height, size[1])
    x, y = point or (left + image.width // 2, top + image.height // 2)
    x = min(max(x - left - width // 2, 0), image.width - width)
    y = min(max(y - top - height // 2, 0), image.height - height)
    return encode(image.crop((x, y, x + width, y + height)), left + x, top + y)


def changed_boxes(before, after):
    """Group nearby changed tiles and reject thin caret/cursor-sized changes."""
    red, green, blue = ImageChops.difference(before.convert("RGB"), after.convert("RGB")).split()
    mask = ImageChops.lighter(ImageChops.lighter(red, green), blue).point(lambda value: 255 if value >= 24 else 0)
    columns, rows = math.ceil(mask.width / 32), math.ceil(mask.height / 32)
    levels = mask.resize((columns, rows), Image.Resampling.BOX)
    active = {(x, y) for y in range(rows) for x in range(columns) if levels.getpixel((x, y)) >= 12}
    boxes = []
    while active:
        pending = [active.pop()]
        component = []
        while pending:
            x, y = pending.pop()
            component.append((x, y))
            for neighbour in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if neighbour in active:
                    active.remove(neighbour)
                    pending.append(neighbour)
        xs, ys = zip(*component)
        left = min(xs) * mask.width // columns
        top = min(ys) * mask.height // rows
        right = math.ceil((max(xs) + 1) * mask.width / columns)
        bottom = math.ceil((max(ys) + 1) * mask.height / rows)
        changed = mask.crop((left, top, right, bottom)).getbbox()
        if changed and changed[2] - changed[0] >= 8 and changed[3] - changed[1] >= 6:
            x0, y0, x1, y1 = changed
            if (x1 - x0) * (y1 - y0) >= 96:
                boxes.append((len(component), (max(0, left + x0 - 8), max(0, top + y0 - 8),
                                               min(mask.width, left + x1 + 8), min(mask.height, top + y1 + 8))))
    return [box for _, box in sorted(boxes, reverse=True)[:2]]


def diff_shot(before, after, point=None):
    old, old_left, old_top = before
    current, left, top = after
    if old.size != current.size or (old_left, old_top) != (left, top):
        return {"status": "geometry_changed", "regions": [local_image(after, point)]}
    boxes = changed_boxes(old, current)
    if not boxes:
        return {"status": "no_significant_change", "regions": []}
    return {"status": "changed", "regions": [encode(current.crop(box), left + box[0], top + box[1]) for box in boxes]}
