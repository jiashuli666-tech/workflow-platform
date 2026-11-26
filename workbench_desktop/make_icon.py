from __future__ import annotations

import argparse
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


def color_distance(rgb: np.ndarray, color: np.ndarray) -> np.ndarray:
    delta = rgb.astype(np.int16) - color.astype(np.int16)
    return np.sqrt(np.square(delta, dtype=np.int32).sum(axis=2))


def border_background(rgb: np.ndarray, background: np.ndarray) -> np.ndarray:
    height, width = rgb.shape[:2]
    distance = color_distance(rgb, background)
    candidate = (distance <= 28) & (rgb.max(axis=2) <= 96)
    background_mask = np.zeros((height, width), dtype=bool)
    queue: deque[tuple[int, int]] = deque()

    for x in range(width):
        for y in (0, height - 1):
            if candidate[y, x] and not background_mask[y, x]:
                background_mask[y, x] = True
                queue.append((y, x))
    for y in range(height):
        for x in (0, width - 1):
            if candidate[y, x] and not background_mask[y, x]:
                background_mask[y, x] = True
                queue.append((y, x))

    while queue:
        y, x = queue.popleft()
        for next_y, next_x in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if (
                0 <= next_y < height
                and 0 <= next_x < width
                and candidate[next_y, next_x]
                and not background_mask[next_y, next_x]
            ):
                background_mask[next_y, next_x] = True
                queue.append((next_y, next_x))

    return background_mask


def edge_distance(background_mask: np.ndarray, limit: int = 4) -> np.ndarray:
    height, width = background_mask.shape
    distance = np.full((height, width), limit + 1, dtype=np.int16)
    queue: deque[tuple[int, int]] = deque()

    for y, x in zip(*np.nonzero(background_mask)):
        distance[y, x] = 0
        queue.append((int(y), int(x)))

    while queue:
        y, x = queue.popleft()
        if distance[y, x] >= limit:
            continue
        for next_y, next_x in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if 0 <= next_y < height and 0 <= next_x < width:
                next_distance = distance[y, x] + 1
                if next_distance < distance[next_y, next_x]:
                    distance[next_y, next_x] = next_distance
                    queue.append((next_y, next_x))

    return distance


def nearest_foreground_colors(
    rgb: np.ndarray, seed_mask: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    height, width = seed_mask.shape
    owners_y = np.full((height, width), -1, dtype=np.int16)
    owners_x = np.full((height, width), -1, dtype=np.int16)
    queue: deque[tuple[int, int, int, int]] = deque()

    for y, x in zip(*np.nonzero(seed_mask)):
        owners_y[y, x] = y
        owners_x[y, x] = x
        queue.append((int(y), int(x), int(y), int(x)))

    while queue:
        y, x, source_y, source_x = queue.popleft()
        for next_y, next_x in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if (
                0 <= next_y < height
                and 0 <= next_x < width
                and owners_y[next_y, next_x] < 0
            ):
                owners_y[next_y, next_x] = source_y
                owners_x[next_y, next_x] = source_x
                queue.append((next_y, next_x, source_y, source_x))

    return owners_y, owners_x


def remove_background(image: Image.Image) -> Image.Image:
    rgb = np.asarray(image.convert("RGB"))
    corners = np.array(
        [rgb[0, 0], rgb[0, -1], rgb[-1, 0], rgb[-1, -1]], dtype=np.float32
    )
    background = np.median(corners, axis=0)
    distance = color_distance(rgb, background)
    pure_background = border_background(rgb, background)
    near_background = edge_distance(pure_background, limit=4) <= 3
    confident_foreground = (~pure_background) & (distance >= 105)
    seed_mask = confident_foreground & (~near_background)
    owners_y, owners_x = nearest_foreground_colors(rgb, seed_mask)

    alpha = (~pure_background).astype(np.float32)
    edge_mask = (~pure_background) & near_background
    valid_owner = edge_mask & (owners_y >= 0) & (owners_x >= 0)

    ys, xs = np.nonzero(valid_owner)
    colors = rgb[ys, xs].astype(np.float32)
    foreground = rgb[owners_y[ys, xs], owners_x[ys, xs]].astype(np.float32)
    direction = foreground - background
    projection = ((colors - background) * direction).sum(axis=1)
    denominator = np.square(direction).sum(axis=1)
    estimated = np.clip(projection / np.maximum(denominator, 1.0), 0.0, 1.0)
    alpha[ys, xs] = estimated

    alpha[alpha < 0.045] = 0.0
    alpha[alpha > 0.985] = 1.0

    rgba = np.zeros((*rgb.shape[:2], 4), dtype=np.uint8)
    rgba[..., :3] = rgb
    rgba[..., 3] = np.round(alpha * 255).astype(np.uint8)

    decontaminate = (alpha > 0.045) & (alpha < 0.985)
    ys, xs = np.nonzero(decontaminate)
    if len(ys):
        observed = rgb[ys, xs].astype(np.float32)
        local_alpha = alpha[ys, xs, None]
        recovered = background + (observed - background) / local_alpha
        rgba[ys, xs, :3] = np.clip(np.round(recovered), 0, 255).astype(np.uint8)

    result = Image.fromarray(rgba, "RGBA")
    bbox = result.getchannel("A").getbbox()
    if bbox is None:
        raise ValueError("No foreground pixels found after background removal")

    subject = result.crop(bbox)
    longest_side = max(subject.size)
    canvas_side = max(1, round(longest_side * 1.16))
    canvas = Image.new("RGBA", (canvas_side, canvas_side), (0, 0, 0, 0))
    offset = ((canvas_side - subject.width) // 2, (canvas_side - subject.height) // 2)
    canvas.alpha_composite(subject, offset)
    return canvas


def make_preview(icon: Image.Image, destination: Path) -> None:
    size = 256
    padding = 28
    preview = Image.new("RGB", (size * 2 + padding * 3, size * 2 + padding * 3), "#d8dce2")
    draw = ImageDraw.Draw(preview)

    checker = Image.new("RGB", (size, size), "#f1f3f5")
    checker_draw = ImageDraw.Draw(checker)
    cell = 16
    for y in range(0, size, cell):
        for x in range(0, size, cell):
            if (x // cell + y // cell) % 2:
                checker_draw.rectangle((x, y, x + cell - 1, y + cell - 1), fill="#cbd0d6")

    compositions = [
        checker,
        Image.new("RGB", (size, size), "#ffffff"),
        Image.new("RGB", (size, size), "#181a1f"),
        Image.new("RGB", (size, size), "#6f5cff"),
    ]
    scaled = icon.resize((size, size), Image.Resampling.LANCZOS)

    for index, background in enumerate(compositions):
        column = index % 2
        row = index // 2
        x = padding + column * (size + padding)
        y = padding + row * (size + padding)
        preview.paste(background, (x, y))
        preview.paste(scaled, (x, y), scaled)
        draw.rectangle(
            (x - 1, y - 1, x + size, y + size),
            outline="#8e96a3",
            width=1,
        )

    preview.save(destination, "PNG")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a transparent PNG and ICO.")
    parser.add_argument("source", type=Path)
    parser.add_argument("--png", type=Path, required=True)
    parser.add_argument("--ico", type=Path, required=True)
    parser.add_argument("--preview", type=Path)
    args = parser.parse_args()

    source = Image.open(args.source)
    transparent = remove_background(source)
    high_resolution = transparent.resize((1024, 1024), Image.Resampling.LANCZOS)

    args.png.parent.mkdir(parents=True, exist_ok=True)
    args.ico.parent.mkdir(parents=True, exist_ok=True)
    high_resolution.save(args.png, "PNG", optimize=True)
    high_resolution.save(
        args.ico,
        format="ICO",
        sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256)],
    )

    if args.preview:
        make_preview(high_resolution, args.preview)

    print(f"PNG: {args.png}")
    print(f"ICO: {args.ico}")
    if args.preview:
        print(f"Preview: {args.preview}")


if __name__ == "__main__":
    main()
