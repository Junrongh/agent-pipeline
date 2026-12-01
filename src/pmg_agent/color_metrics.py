"""Host-computed sRGB colour feedback, using the comparison gallery's exact Lab metrics."""
import hashlib
import io

import cv2
import numpy as np
from PIL import Image, ImageCms, ImageOps
from scipy.ndimage import gaussian_filter
from scipy.stats import wasserstein_distance
from skimage.color import rgb2lab

KEYS = ('lightness_w1', 'palette_lab_emd')
VERSION = 'lab-grid8-w1-v1'
TEXTURE_VERSION = 'lab-L-gaussian-reflect-v1'
TEXTURE_SCALES = (1, 4, 16)
MIN_REFERENCE_CONTRAST = 1e-6


def texture_metrics(reference_light, render_light):
    """Overlapping Gaussian high-pass contrasts at fixed pixel scales; not pass/fail scores."""
    def contrast(a, sigma):
        return float((a - gaussian_filter(a, sigma=sigma, mode='reflect')).std())
    rows = []
    for sigma in TEXTURE_SCALES:
        ref, candidate = contrast(reference_light, sigma), contrast(render_light, sigma)
        rows.append({'sigma_px': sigma, 'reference_std': ref, 'render_std': candidate,
                     'ratio_to_reference': candidate/ref if ref > MIN_REFERENCE_CONTRAST else None})
    return {'version': TEXTURE_VERSION, 'units': 'Lab L*', 'scales': rows,
            'reference_L_std': float(reference_light.std()), 'render_L_std': float(render_light.std()),
            'interpretation': 'Overlapping high-pass scales, not independent bands. Ratios above 1 mean stronger '
                'contrast than reference, below 1 weaker; near 1 does not prove matching structure. '
                'Use with images, not as calibrated acceptance thresholds. Null ratios indicate near-flat reference.'}


def load(path):
    data = path.read_bytes()
    with Image.open(io.BytesIO(data)) as source:
        image = ImageOps.exif_transpose(source)
        if image.mode not in ("RGB", "RGBA", "L", "LA", "P"):
            raise ValueError(f"{path}: expected an 8-bit RGB, grayscale or palette image")
        if image.convert("RGBA").getchannel("A").getextrema()[0] < 255:
            raise ValueError(f"{path}: composite transparency onto a common background first")
        profile = image.info.get("icc_profile")
        if profile:
            image = image.convert("L" if image.mode in ("L", "LA") else "RGB")
            image = ImageCms.profileToProfile(image, io.BytesIO(profile), ImageCms.createProfile("sRGB"), outputMode="RGB")
        rgb = image.convert("RGB")
    return rgb, {"path": str(path), "sha256": hashlib.sha256(data).hexdigest(), "size": list(rgb.size)}


def palette(lab):
    # Fixed 8 x 8 x 8 Lab grid. Retain the actual color centroid of each occupied bin.
    points = lab.reshape(-1, 3)
    bins = np.clip(np.floor((points + [0, 128, 128]) / [12.5, 32, 32]), 0, 7).astype(int)
    ids = bins @ np.array([64, 8, 1])
    counts = np.bincount(ids, minlength=512)
    used = counts > 0
    centers = [np.bincount(ids, weights=channel, minlength=512)[used] / counts[used] for channel in points.T]
    return np.column_stack([counts[used] / counts.sum(), *centers]).astype("float32")


def measure(reference, render):
    images = [load(path) for path in (reference, render)]
    if images[0][0].size != images[1][0].size:
        raise ValueError('Colour comparison requires equal image dimensions')
    labs = [rgb2lab(np.asarray(im, dtype=float) / 255) for im, _ in images]
    emd, _, _ = cv2.EMD(palette(labs[0]), palette(labs[1]), cv2.DIST_L2)
    return {'status': 'ok', 'version': VERSION,
            'texture': texture_metrics(labs[0][..., 0], labs[1][..., 0]),
            'reference_sha256': images[0][1]['sha256'], 'render_sha256': images[1][1]['sha256'],
            'values': {'lightness_w1': float(wasserstein_distance(labs[0][..., 0].ravel(), labs[1][..., 0].ravel())),
                       'palette_lab_emd': float(emd)},
            'mean_lab': {role: lab.mean(axis=(0, 1)).tolist() for role, lab in zip(('reference', 'render'), labs)}}


def _texture_change(current, previous):
    """Compare compatible high-pass measurements without inventing near-flat ratios."""
    prior_scales = {row['sigma_px']: row for row in previous['scales']}
    scales = []
    for row in current['scales']:
        before = prior_scales.get(row['sigma_px'])
        if before is None:
            continue
        ratio, prior_ratio = row['ratio_to_reference'], before['ratio_to_reference']
        scales.append({'sigma_px': row['sigma_px'],
                       'render_std_delta': row['render_std'] - before['render_std'],
                       'ratio_delta': ratio - prior_ratio if ratio is not None and prior_ratio is not None else None})
    return {'render_L_std_delta': current['render_L_std'] - previous['render_L_std'], 'scales': scales}


def feedback(current, rows):
    result = dict(current)
    previous = rows[-1] if rows else None
    valid = [r for r in rows if r.get('color_metrics', {}).get('status') == 'ok'
             and r['color_metrics'].get('reference_sha256') == current.get('reference_sha256')
             and r['color_metrics'].get('version') == current.get('version')]
    result['interpretation'] = ('Both errors are lower-is-better; positive deltas mean regression. '
        'Lab EMD includes lightness, chroma and colour area proportions. Compare the images and preserve structure; '
        'do not flatten texture to improve colour statistics. These measurements do not override the judge.')
    if current.get('status') != 'ok':
        return result
    if previous and previous in valid:
        result['versus_previous'] = {'round': previous['round'], 'build': previous['build'],
            'delta': {k: current['values'][k] - previous['color_metrics']['values'][k] for k in KEYS}}
        texture = current.get('texture')
        prior_texture = previous['color_metrics'].get('texture', {})
        if texture and prior_texture.get('version') == texture['version']:
            result['texture'] = {**texture, 'versus_previous': {
                'round': previous['round'], 'build': previous['build'],
                **_texture_change(texture, prior_texture)}}
    result['best_previous'] = {}
    for key in KEYS if valid else ():
        best = min(valid, key=lambda row: row['color_metrics']['values'][key])
        value = best['color_metrics']['values'][key]
        result['best_previous'][key] = {'round': best['round'], 'build': best['build'],
                                        'value': value, 'delta': current['values'][key] - value}
    return result
