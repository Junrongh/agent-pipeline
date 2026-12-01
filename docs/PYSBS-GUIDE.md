# pysbs quick reference

This reference covers pysbs 2021.2.2 as shipped with the SAT. The examples have been compiled and rendered with the local Designer. Look up unfamiliar SDK methods and parameter signatures with `pmg query_pysbs_docs(query)` before using them, including APIs for exposing graph parameters. Search short symbols or related words when a tentative method name has no documented match. Installed library discovery and parameter checks are covered in Library nodes below.

## build.py skeleton

Do not generate, embed, or link external resources (SVG, bitmap, or non-sbs:// packages). Structure validation allows only built-in atomic filters and installed sbs:// library graphs. Construct complex motifs with procedural nodes; the reference image is visual input only.

`build.py` sits at the root of the task cwd and is run by the pipeline (do not run it yourself or call sbscooker/sbsrender). `new_document()` returns a context with the `sbs://` library path configured, the document and the graph; the document is saved where the pipeline expects it.

```python
from pysbs import sbsenum, sbslibrary
from pmg_agent.sbs_build import new_document

ctx, doc, graph = new_document()          # graph identifier is material

# Library node: sbs://<package>.sbs/<graph>; a package alone takes its first graph. Parameters use the library graph's parameter identifiers.
bricks = graph.createCompInstanceNodeFromPath(doc, 'sbs://pattern_brick_1.sbs/brick_1', aGUIPos=[0, 0, 0],
                                              aParameters={'scale': 8, 'interstice_width': 0.06})
noise = graph.createCompInstanceNodeFromPath(doc, 'sbs://noise_clouds_2.sbs', aGUIPos=[0, 150, 0])

# Atomic node: FilterEnum; parameter keys may be CompNodeParamEnum or parameter identifier strings.
mix = graph.createCompFilterNode(sbsenum.FilterEnum.BLEND, aGUIPos=[150, 0, 0], aParameters={
    sbsenum.CompNodeParamEnum.BLENDING_MODE: sbsenum.BlendBlendingModeEnum.MULTIPLY,
    sbsenum.CompNodeParamEnum.OPACITY: 0.3})

# Grayscale to colour: gradient map.
colour = graph.createGradientMapNode(aGUIPos=[300, 0, 0], aKeyValues=[
    sbslibrary.GradientKey(aPosition=0.0, aValue=[0.20, 0.18, 0.16, 1]),
    sbslibrary.GradientKey(aPosition=1.0, aValue=[0.62, 0.28, 0.20, 1])])

# The single output: usage must be BASECOLOR.
output = graph.createOutputNode(aIdentifier='basecolor', aGUIPos=[450, 0, 0], aUsages={
    sbsenum.UsageEnum.BASECOLOR: {sbsenum.UsageDataEnum.COMPONENTS: sbsenum.ComponentsEnum.RGBA}})

graph.connectNodes(aLeftNode=bricks, aRightNode=mix, aRightNodeInput=sbsenum.InputEnum.DESTINATION)
graph.connectNodes(aLeftNode=noise, aRightNode=mix, aRightNodeInput=sbsenum.InputEnum.SOURCE)
graph.connectNodes(aLeftNode=mix, aRightNode=colour)
graph.connectNodes(aLeftNode=colour, aRightNode=output)
doc.writeDoc()
```

## Connections

### Exposing a library instance parameter

Use the project helper before `doc.writeDoc()` for library-instance controls. Pass the intended default explicitly, preferably the same variable used to configure the instance. Native PySBS exposure can copy the library default. The helper sets the graph input default and the runner verifies it in the saved SBS before cook. Nodes sharing an exposed identifier must agree on its default.

```python
from pmg_agent.sbs_build import expose_parameter
expose_parameter(doc, graph, bricks, 'scale', 8)
```

This SAT version implements the method for library instance nodes. It raises `NotImplementedError` for a built-in filter parameter. For such controls, use a library instance with a suitable input or edit the constant on the filter node. Let PySBS serialize graph inputs and parameter functions.

### Connecting nodes

`graph.connectNodes(aLeftNode, aRightNode, aLeftNodeOutput=None, aRightNodeInput=None)`: when omitted, the first output/input is used. Atomic node inputs take `sbsenum.InputEnum` (such as `SOURCE`, `DESTINATION`, `OPACITY`, `INPUT1`) or the identifier strings in the table below; library node inputs and outputs take the identifier strings listed by `describe_library`, for example `aLeftNodeOutput='output'`.

## Common atomic nodes (FilterEnum)

| Node | Inputs | Main parameter identifiers |
|---|---|---|
| `UNIFORM` | none | `colorswitch`, `outputcolor` |
| `BLEND` | `source`, `destination`, `opacity` (mask) | `blendingmode`, `opacitymult` |
| `GRADIENT` (use `createGradientMapNode`) | `input1` | `colorswitch`, `addressingrepeat` |
| `LEVELS` | `input1` | `levelinlow`, `levelinhigh`, `levelinmid`, `leveloutlow`, `levelouthigh` |
| `HSL` | `input1` | `hue`, `saturation`, `luminosity` |
| `BLUR` / `SHARPEN` | `input1` | `intensity` |
| `TRANSFORMATION` | `input1` | `matrix22`, `offset` |
| `WARP` | `input1`, `inputgradient` | `intensity` |
| `DIRECTIONALWARP` | `input1`, `inputintensity` | `intensity`, `warpangle` |
| `EMBOSS` | `input1`, `inputgradient` | `intensity`, `lightangle`, `highlightcolor`, `shadowcolor` |
| `DISTANCE` | `mask`, `source` | `colorswitch`, `distance`, `combinedistance` |
| `GRAYSCALECONVERSION` | `input1` | `channelsweights` |
| `SHUFFLE` | `input1`, `input2` | `channelred`, `channelgreen`, `channelblue`, `channelalpha` |

Blending modes `sbsenum.BlendBlendingModeEnum`: `COPY`, `ADD`, `SUBSTRACT`, `MULTIPLY`, `ADD_SUB`, `MAX`, `MIN`, `SWITCH`, `DIVIDE`, `OVERLAY`, `SCREEN`, `SOFT_LIGHT`.

Notes:

- `UNIFORM` is grayscale by default. To output a colour, set `COLOR_MODE: sbsenum.ColorModeEnum.COLOR` and then `OUTPUT_COLOR: [r, g, b, a]` (0–1). Otherwise it outputs grayscale 0, and a multiply blend turns the whole image black.
- All colours are `[r, g, b, a]` in 0–1.
- Do not set `OUTPUT_SIZE`; the pipeline fixes the render size at 512×512.

## Library nodes

> **Hard constraint — clamped parameter ranges:** The pipeline validates library-instance parameters against the installed library graph's slider bounds and fails the `parameters` step before compilation if a value is outside `[min, max]` when `clamp=True` (for example, `noise_bnw_spots_1` clamps `scale` to `[1, 8]`; `scale=16` fails). Always call `describe_library(name)` to verify parameter ranges before introducing a new library node, setting a previously unqueried parameter, or raising a `scale` parameter during `revise`. Keep values within the reported clamped bounds; do not infer limits from another noise node or wait for `repair` to discover them. Unclamped slider bounds are not hard limits.

`describe_library` reports slider `min`, `max`, and `clamp` alongside parameter types and defaults. These are available through the documented PySBS `SBSParamInput.getMinValue()`, `getMaxValue()`, and `getClamp()` methods (inspectable via `pmg query_pysbs_docs("SBSParamInput")`). A missing bound (`None`) is not a verified numeric limit.

A library package and its graph are not always named the same; for example the graph in `pattern_brick_1.sbs` is `brick_1`. Do not guess names or parameters. Call these MCP tools through the agent tool interface; these examples are not Python code for `build.py` or shell commands:

```text
pmg list_libraries("*brick*")
pmg describe_library("pattern_brick_1")
```

The first lists package names; the second reports the graph path, parameter types/defaults and slider bounds, plus image inputs and outputs.

Common packages confirmed to exist (426 in total; 63 `noise_*`, 26 `pattern_*`):

- Patterns: `pattern_tile_generator`, `tile_generator`, `tile_generator_color`, `tile_sampler`, `tile_random`, `pattern_brick_1`, `pattern_checker_1`, `pattern_weave_1`, `pattern_stripes`, `pattern_fibers_1`, `pattern_shape`, `pattern_polygon_2`, `pattern_splatter_circular`, `pattern_scratches_generator`, `shape`, `gradient_linear_1`, `gradient_axial`
- Noises: `noise_perlin_noise`, `noise_gaussian_noise`, `noise_clouds_1`, `noise_clouds_2`, `noise_cells_1`, `cells_4`, `noise_crystal_1`, `noise_fractal_sum_base`, `noise_bnw_spots_1`, `noise_grunge_map_001`, `noise_grunge_map_002`, `noise_directional_noise_1`, `noise_moisture_noise`, `noise_dirt_1`, `noise_creased`, `noise_fur_1`
- Processing: `histogram_scan`, `histogram_range`, `auto_levels`, `invert`, `highpass`, `edge_detect`, `blur_hq`, `non_uniform_blur`, `flood_fill`, `flood_fill_2`, `make_it_tile_patch`, `rgba_merge`, `rgba_split`, `height_blend`, `color_match`, `material_color_blend`

## Known pitfall: a BLEND on the colour path renders solid black

- Inspect source/destination values, channel types, colour modes, mask, opacity, alpha and downstream connections. A black render alone does not identify the failing node or prove a Designer or blending-mode fault.
- Keep colour content, grayscale masks and alpha coverage distinct. Convert grayscale to colour when it supplies colour content; connect coverage signals to mask or opacity inputs.
- During `revise`, inspect the pipeline render or, when available, use `pmg preview_node(output_id)` on selected BLEND inputs and outputs to locate where the image becomes black. Previews show the supplied base build, not edits from the current call. Without previews, use the supplied render and diagnostics; do not run an independent compile or render.
- When one scalar field can represent the appearance, combining grayscale masks before a gradient map is an optional fallback. Independent colour layers and alpha compositing remain valid; preserve distinct appearance and coverage controls where needed.
- Assess changes only from a returned render of that exact script: use pmg trial_render() when explicitly available, otherwise wait for the next pipeline render.

## Library pattern sizing

- `pattern_checker_1/checker_1`: for N checks per axis, set `Tiling = N / 2`; verify the visible count from the pipeline render during `revise`.
- `pattern_shape/shape`: `Tiling = N` gives one centred square per cell, but `Size` does not map linearly to its share of the cell width. During `revise`, calibrate from the pipeline render or, when available, `pmg preview_node(output_id)` for the supplied base build. Verify adjustments with pmg trial_render() when explicitly available, otherwise submit and assess the next pipeline render.
