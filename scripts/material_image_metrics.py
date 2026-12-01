"""Reference-conditioned metrics for two opaque sRGB material swatches."""
import argparse
import hashlib
import io
import json
import math
import tempfile
import sys
from importlib.metadata import version
from itertools import combinations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from pmg_agent.color_metrics import load, palette

import cv2
import numpy as np
from PIL import Image, ImageCms, ImageOps
from scipy.stats import wasserstein_distance
from skimage.color import rgb2lab
from skimage.metrics import structural_similarity



def score(value, direction="lower", reason=None):
    if value is None:
        return {"value": None, "better": direction, "status": "not_applicable", "reason": reason}
    return {"value": float(value), "better": direction, "status": "ok"}



def pattern(light):
    centered = light - light.mean()
    if np.std(light) < 1e-8:
        return None, None
    power = abs(np.fft.fft2(centered)) ** 2
    acf = np.fft.ifft2(power).real
    # One-sided spectral share of the strongest conjugate pair. Use the full
    # spectrum denominator so low-frequency gradients don't inflate confidence.
    height, width = light.shape
    fy, fx = np.meshgrid(np.fft.fftfreq(height), np.fft.fftfreq(width), indexing="ij")
    frequency = np.hypot(fx, fy)
    valid = (frequency >= 2 / min(light.shape)) & (frequency <= 0.25)
    peak = None
    if valid.any():
        row, col = np.unravel_index(np.argmax(np.where(valid, power, -1)), power.shape)
        share = 2 * power[row, col] / power.sum()
        if share >= 0.05:
            peak = {"period_px": float(1 / frequency[row, col]),
                    "normal_degrees": float(np.degrees(np.arctan2(fy[row, col], fx[row, col])) % 180),
                    "power_share": float(share)}
    return acf / acf[0, 0], peak


def basic_metrics(left, right):
    labs = [rgb2lab(image) for image in (left, right)]
    a, b = [lab[..., 0] for lab in labs]
    (acf_a, peak_a), (acf_b, peak_b) = [pattern(light) for light in (a, b)]
    acf_error = None
    if acf_a is not None and acf_b is not None:
        acf_error = np.sqrt(np.mean((acf_a - acf_b) ** 2))
    period_error = angle_error = None
    if peak_a and peak_b:
        period_error = abs(math.log2(peak_b["period_px"] / peak_a["period_px"]))
        angle_error = abs((peak_b["normal_degrees"] - peak_a["normal_degrees"] + 90) % 180 - 90)
    reason = "No qualifying dominant frequency in one or both images."
    emd, _, _ = cv2.EMD(palette(labs[0]), palette(labs[1]), cv2.DIST_L2)
    metrics = {
        "rgb_ssim": score(structural_similarity(left, right, channel_axis=-1, data_range=1), "higher"),
        "lightness_w1": score(wasserstein_distance(a.ravel(), b.ravel())),
        "palette_lab_emd": score(emd),
        "acf_rmse": score(acf_error, reason="Normalized autocorrelation is undefined for constant lightness."),
        "dominant_period_error_octaves": score(period_error, reason=reason),
        "dominant_axis_error_degrees": score(angle_error, reason=reason),
        "render_repeat_detected": score(int(bool(peak_b)) if peak_a else None, "higher",
                                        "Reference has no qualifying dominant frequency.")
    }
    return metrics, {"reference": peak_a, "render": peak_b}


def correlation(x, y):
    x, y = x - x.mean(), y - y.mean()
    denom = np.sqrt(np.mean(abs(x) ** 2) * np.mean(abs(y) ** 2))
    return np.mean(x * y.conj()) / denom if denom > 1e-12 else 0.0


def stsim2_global(left, right):
    from pyrtools.pyramids import SteerablePyramidFreq

    # Global-window additive pooling. Decimated coarse bands are compared
    # on their own grid; subsample fine magnitudes at corresponding positions.
    bands = [SteerablePyramidFreq(image @ [0.2126, 0.7152, 0.0722], height=3, order=3,
                                  is_complex=True).pyr_coeffs for image in (left, right)]
    terms = []
    keys = [(scale, orientation) for scale in range(3) for orientation in range(4)]
    for key in [*keys, "residual_highpass"]:
        a, b = (bank[key] for bank in bands)
        product = 1.0
        for x, y in [(abs(a.mean()), abs(b.mean())), (a.std(), b.std())]:
            product *= (2 * x * y + 1e-8) / (x*x + y*y + 1e-8)
        for axis in (0, 1):
            ra, rb = (correlation(k, np.roll(k, 1, axis)) for k in (a, b))
            product *= max(0.0, 1 - 0.5 * abs(ra - rb))
        terms.append(product ** 0.25)
    for k, j in combinations(keys, 2):
        same_scale = k[0] == j[0]
        adjacent = j[0] == k[0] + 1 and j[1] == k[1]
        if same_scale or adjacent:
            correlations = []
            for bank in bands:
                fine, coarse = abs(bank[k]), abs(bank[j])
                if adjacent:
                    fine = fine[::2, ::2][:coarse.shape[0], :coarse.shape[1]]
                correlations.append(correlation(fine, coarse))
            terms.append(1 - 0.5 * abs(correlations[0] - correlations[1]))
    return np.mean(terms)


def feature_swd(images):
    import torch
    from torchvision.models import VGG19_Weights, vgg19

    features = vgg19(weights=VGG19_Weights.IMAGENET1K_V1).features.eval()
    x = (images - images.new_tensor([0.485, 0.456, 0.406])[None, :, None, None])
    x = x / images.new_tensor([0.229, 0.224, 0.225])[None, :, None, None]
    random = torch.Generator().manual_seed(0)
    losses = []
    for index, layer in enumerate(features):
        x = layer(x)
        if index in (1, 6, 11, 20, 29):
            directions = torch.nn.functional.normalize(torch.randn(32, x.shape[1], generator=random), dim=1)
            projections = directions @ x.flatten(2)
            sorted_values = projections.sort(dim=-1).values
            losses.append((sorted_values[0] - sorted_values[1]).square().mean())
        if index == 29:
            break
    return torch.stack(losses).mean().item()


def full_metrics(left, right):
    import torch
    from torchmetrics.functional.image.dists import deep_image_structure_and_texture_similarity
    from torchmetrics.functional.image.lpips import learned_perceptual_image_patch_similarity

    images = torch.from_numpy(np.stack([left, right])).permute(0, 3, 1, 2).float().contiguous()
    a, b = images.split(1)
    with torch.inference_mode():
        return {
            "dists": score(deep_image_structure_and_texture_similarity(a, b).item()),
            "lpips_alex": score(learned_perceptual_image_patch_similarity(a, b, normalize=True).item()),
            "vgg19_sliced_wasserstein_squared": score(feature_swd(images)),
            "stsim2_global": score(stsim2_global(left, right), "higher"),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("render", type=Path)
    parser.add_argument("--output", "-o", type=Path, help="also save the JSON to this file")
    parser.add_argument("--basic", action="store_true", help="skip the four metrics requiring model or pyramid libraries")
    parser.add_argument("--resize-render", action="store_true", help="resample render to reference size (same aspect ratio)")
    args = parser.parse_args()
    if args.output and args.output.resolve() in (args.reference.resolve(), args.render.resolve()):
        parser.error("output must differ from both input paths")
    try:
        (ref, ref_info), (render, render_info) = [load(path) for path in (args.reference, args.render)]
        if ref.size != render.size:
            if not args.resize_render or ref.width * render.height != render.width * ref.height:
                parser.error("sizes differ: use matching UV crops, or --resize-render for equal aspect ratios")
            render = render.resize(ref.size, Image.Resampling.LANCZOS)
        minimum = 7 if args.basic else 64
        if min(ref.size) < minimum:
            parser.error(f"selected metrics require both sides >= {minimum}px")
        left, right = [np.asarray(im, dtype=float) / 255 for im in (ref, render)]
        metrics, peaks = basic_metrics(left, right)
        packages = ["numpy", "scipy", "scikit-image", "Pillow"]
        if not args.basic:
            metrics.update(full_metrics(left, right))
            packages.extend(["torch", "torchvision", "torchmetrics", "pyrtools"])
        result = {"protocol": "pmg-image-pair-v1", "reference": ref_info, "render": render_info,
                  "render_resized": ref_info["size"] != render_info["size"], "basic_only": args.basic,
                  "versions": {name: version(name) for name in packages}, "opencv": cv2.__version__,
                  "metrics": metrics, "dominant_frequency": peaks}
        output = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=args.output.parent, delete=False) as stream:
                temporary = Path(stream.name)
            try:
                temporary.write_text(output + "\n", encoding="utf-8")
                temporary.replace(args.output)
            finally:
                temporary.unlink(missing_ok=True)
        print(output)
    except (OSError, ImportError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"Evaluation failed: {exc}\n")


if __name__ == "__main__":
    main()
