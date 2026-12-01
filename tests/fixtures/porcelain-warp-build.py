from pysbs import sbsenum, sbslibrary
from pmg_agent.sbs_build import new_document, expose_parameter

ctx, doc, graph = new_document()

# Coupled geometry: one square repeat contains four staggered rows.
# One integer safe-transform control repeats both axes together, preserving fan proportions.
REPEATS = 5
RINGS = 6
OUTER_RADIUS = 0.498
RING_SPACING = 0.082
LINE_WIDTH = 0.024

serial = 0
def atomic(kind, params=None):
    global serial
    serial += 1
    return graph.createCompFilterNode(kind, aGUIPos=[(serial % 12)*170, (serial//12)*150, 0], aParameters=params or {})

def connect(left, right, port=None):
    graph.connectNodes(aLeftNode=left, aRightNode=right, aRightNodeInput=port)

def blend(dst, src, mode, opacity=1.0, mask=None):
    node = atomic(sbsenum.FilterEnum.BLEND, {
        sbsenum.CompNodeParamEnum.BLENDING_MODE: mode,
        sbsenum.CompNodeParamEnum.OPACITY: opacity})
    connect(dst, node, sbsenum.InputEnum.DESTINATION)
    connect(src, node, sbsenum.InputEnum.SOURCE)
    if mask is not None:
        connect(mask, node, sbsenum.InputEnum.OPACITY)
    return node

def disc(radius):
    global serial
    serial += 1
    return graph.createCompInstanceNodeFromPath(doc, 'sbs://pattern_shape.sbs/shape',
        aGUIPos=[-900, serial*90, 0], aParameters={
            'Tiling': 1, 'Pattern': 2, 'Size': radius*2.0,
            'Size_xy': [1.0, 1.0], 'non_square_expansion': False})

def place(node, cx, cy):
    n = atomic(sbsenum.FilterEnum.TRANSFORMATION, {
        'matrix22': [1.0, 0.0, 0.0, 1.0],
        'offset': [0.5-cx, 0.5-cy],
        sbsenum.CompNodeParamEnum.TILING_MODE: sbsenum.TilingEnum.NO_TILING})
    # Override inherited tiling explicitly so off-canvas disks cannot wrap
    # back over earlier rows in the compositing order.
    n.setParameterValue(sbsenum.CompNodeParamEnum.TILING_MODE,
        sbsenum.TilingEnum.NO_TILING,
        sbsenum.ParamInheritanceEnum.ABSOLUTE)
    connect(node, n)
    return n

black = atomic(sbsenum.FilterEnum.UNIFORM, {'colorswitch': 0, 'outputcolor': [0.0, 0.0, 0.0, 1.0]})
outer = disc(OUTER_RADIUS)
ring_field = black
for i in range(RINGS):
    radius = OUTER_RADIUS - i*RING_SPACING
    outside = outer if i == 0 else disc(radius)
    inside = disc(radius-LINE_WIDTH)
    band = blend(outside, inside, sbsenum.BlendBlendingModeEnum.SUBSTRACT)
    ring_field = blend(ring_field, band, sbsenum.BlendBlendingModeEnum.MAX)

# Paint complete disks back to front. Later disks hide earlier ring segments,
# making the continuous interlocking scallops rather than intersecting circles.
cell = black
for row in range(-2, 6):
    cy = row*0.25
    centers = [-0.5, 0.5, 1.5] if row % 2 == 0 else [0.0, 1.0]
    for cx in centers:
        coverage = place(outer, cx, cy)
        ink = place(ring_field, cx, cy)
        cell = blend(cell, ink, sbsenum.BlendBlendingModeEnum.COPY, mask=coverage)

# Repeat the complete periodic cell without overlapping or resizing stamps.
repeat = graph.createCompInstanceNodeFromPath(doc, 'sbs://safe_transform.sbs/safe_transform_grayscale',
    aGUIPos=[2200, 0, 0], aParameters={
        'tile': REPEATS, 'rotation': 0.0, 'offset': [0.0, 0.0]})
connect(cell, repeat, 'input')
expose_parameter(doc, graph, repeat, 'tile', REPEATS)

soft = atomic(sbsenum.FilterEnum.BLUR, {'intensity': 0.40})

clouds = graph.createCompInstanceNodeFromPath(doc, 'sbs://noise_clouds_2.sbs/clouds_2',
    aGUIPos=[2200, 250, 0], aParameters={'scale': 5, 'disorder': 0.0})
# Slight continuous distortion softens the mechanical contour regularity.
contour = atomic(sbsenum.FilterEnum.WARP, {'intensity': 0.30})
connect(repeat, contour, 'input1')
connect(clouds, contour, 'inputgradient')
connect(contour, soft)
# Low contrast variation is confined to the blue pigment by multiplication.
pigment_range = atomic(sbsenum.FilterEnum.LEVELS, {
    'leveloutlow': [0.84, 0.84, 0.84, 0.0],
    'levelouthigh': [1.0, 1.0, 1.0, 1.0]})
connect(clouds, pigment_range)
pigment = blend(soft, pigment_range, sbsenum.BlendBlendingModeEnum.MULTIPLY)

fine = graph.createCompInstanceNodeFromPath(doc, 'sbs://noise_gaussian_noise.sbs/gaussian_noise',
    aGUIPos=[2200, 450, 0], aParameters={'scale': 48, 'disorder': 0.0})
expose_parameter(doc, graph, fine, 'scale', 48)
textured = blend(pigment, fine, sbsenum.BlendBlendingModeEnum.ADD_SUB, opacity=0.045)

colour = graph.createGradientMapNode(aGUIPos=[2600, 0, 0], aKeyValues=[
    sbslibrary.GradientKey(aPosition=0.0, aValue=[0.76, 0.81, 0.84, 1.0]),
    sbslibrary.GradientKey(aPosition=0.50, aValue=[0.52, 0.62, 0.71, 1.0]),
    sbslibrary.GradientKey(aPosition=1.0, aValue=[0.27, 0.35, 0.48, 1.0])])
connect(textured, colour)
output = graph.createOutputNode(aIdentifier='basecolor', aGUIPos=[2800, 0, 0], aUsages={
    sbsenum.UsageEnum.BASECOLOR: {sbsenum.UsageDataEnum.COMPONENTS: sbsenum.ComponentsEnum.RGBA}})
# Apply a neutral, typed colour grain after palette mapping so both
# the porcelain ground and the blue strokes retain visible fine variation.
grain_colour = graph.createGradientMapNode(aGUIPos=[2600, 300, 0], aKeyValues=[
    sbslibrary.GradientKey(aPosition=0.0, aValue=[0.0, 0.0, 0.0, 1.0]),
    sbslibrary.GradientKey(aPosition=1.0, aValue=[1.0, 1.0, 1.0, 1.0])])
connect(fine, grain_colour)
finished = blend(colour, grain_colour, sbsenum.BlendBlendingModeEnum.ADD_SUB, opacity=0.075)
connect(finished, output)
doc.writeDoc()
