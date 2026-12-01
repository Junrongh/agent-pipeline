# Reference-conditioned visual rubric

Version: `rubric-1113-draft-1`. English terminology alignment; rule IDs and evaluation dimensions are unchanged.

## 1. Principles

Inspect **primary organization, colour mapping and surface detail** together. These are three aspects of one image, not mutually exclusive material categories.

- **Primary organization** describes the units, continuous forms and spatial relationships that organize the image.
- **Colour mapping** describes overall colour, assignment of colours to objects, and colour variation.
- **Surface detail** describes local texture attached to primary forms or a continuous substrate, including scale, contrast and distribution.

Generic rules specify which property to inspect. Reference checks specify what that property looks like in this image. Shape names, colours, arrangements and texture names are open descriptions, not closed categories. Examples explain properties without restricting classification.

Observe the reference and state concrete facts before organizing them into rules and checking for omissions. Never invent content to fill a table. Each check must identify its target, visible feature and comparison basis. "Similar shape" or "natural texture" alone is not an actionable check.

For this tileable 2D appearance target, seamless border continuity takes precedence over reproducing non-periodic global illumination gradients or local cast shadows that conflict with periodic texture. Retain supported local colour variation. Record lighting ambiguity and this tradeoff rather than requiring the conflicting gradient in a reference check. Colour-distribution errors are diagnostics, not proof that this priority is wrong.

## 2. Overview

| Layer | Entry | Generic rules |
|---|---|---:|
| Primary organization | S1 Primary unit morphology | 5 |
| Primary organization | S2 Scale and spatial distribution | 6 |
| Primary organization | S3 Arrangement and relationships | 4 |
| Colour mapping | C1 Overall colour character | 3 |
| Colour mapping | C2 Colour roles | 3 |
| Colour mapping | C3 Colour variation | 3 |
| Surface detail | T1 Detail composition and scale | 3 |
| Surface detail | T2 Detail contrast and prominence | 3 |
| Surface detail | T3 Detail distribution and host relationships | 4 |
| **Total** | **Nine entries** | **34** |

IDs refer to this rubric, not shape categories from older libraries. Rule counts are not a scoring denominator. A rule may produce multiple reference checks or be inapplicable to an image.

## 3. Primary organization

### S1. Primary unit morphology

Describe the forms that organize the image and each form's own morphology. Organizational role determines a primary unit, not area alone: small infill elements or connectors may be essential. Continuous textures need not be divided into discrete units.

| ID | Generic rule | Reference facts and comparison requirements |
|---|---|---|
| S1.a | Primary unit composition | Describe the types of organizing units or continuous forms and combinations of form types. Preserve necessary types without omitting them or introducing types that change the primary organization. Type count is not instance count. |
| S1.b | Silhouette shape | Describe each type's overall silhouette, constituent parts and identifying features in open terms. Preserve evidenced features such as sides, lobes, holes, curvature, branches or ends. Use such attributes only when supported by the image. |
| S1.c | Intrinsic proportions | Describe relative length, width, thickness, side lengths or proportions among parts within a unit. Preserve proportions that establish the form's identity. |
| S1.d | Boundary and end/corner characteristics | Describe edge straightness or curvature, regularity, damage, ends and corners, and whether the silhouette transition is sharp or diffuse. Preserve these boundary properties. |
| S1.e | Variation within a form type | Describe consistency and the manner and range of variation in shape and intrinsic proportions among units of one type. Preserve that regularity or variation without demanding instance-by-instance correspondence of random silhouettes. |

**Scope:** Size relative to the frame and size relationships between units belong to S2; connections and nesting between objects belong to S3. S1.b describes parts of one unit, including holes, whereas S3 describes enclosure and inside/outside relationships among objects. S1.d concerns boundary geometry and silhouette transitions; edge colouring belongs to C and attached fine texture to T. Colour may identify an object, such as "the pale unit", without being evaluated again under S1.

Without stable independent units, S1.a may require continuous forms and prohibit invented grid-like segmentation. Describe recognizable continuous contours where present; decide applicability of other properties from evidence.

### S2. Scale and spatial distribution

Describe the size, orientation and occupancy of primary organization within the image. Continuous forms may be described through band width, undulation scale or spacing of recognizable structures without requiring discrete particles.

| ID | Generic rule | Reference facts and comparison requirements |
|---|---|---|
| S2.a | Scale relative to the frame | Describe primary unit or continuous structure size, width or repeat scale relative to the image frame. Preserve this scale under comparable cropping and inspection scope. |
| S2.b | Size composition and variation | Describe relative sizes between types, the size range within a type and size hierarchy. Preserve the size mixture and degree of variation. |
| S2.c | Orientation distribution | Describe dominant directions, combinations, dispersion and changes of orientation with position. Preserve the orientation pattern; no dominant direction can itself be a requirement. |
| S2.d | Density and coverage | Describe sparsity or density, area coverage of different unit types and unoccupied space. Preserve these occupancy relationships, including small but essential units. |
| S2.e | Spacing and uniformity | Describe distances between adjacent units or structures, gap widths and their uniformity. Preserve these spacing patterns. |
| S2.f | Spatial variation of distribution | Describe positional changes in size, density or clustering, including local clusters, voids and gradients. Preserve the spatial variation pattern. |

**Scope:** S2.b describes the overall size composition; S2.f describes where size or other distribution properties change. Give one primary requirement per fact. Local directional clustering and orientation fields belong to S2.c. S2.e concerns spacing, while S3 concerns adjacency and arrangement relationships. Density of attached detail belongs to T3 and cannot be substituted with primary-unit density.

### S3. Arrangement and relationships

Describe how objects are organized relative to one another. Infer relationships from the visible image; staggered arrangement, weaving and infill are possible descriptions, not prescribed categories.

| ID | Generic rule | Reference facts and comparison requirements |
|---|---|---|
| S3.a | Arrangement pattern | Describe arrangement, repetition, alignment, offsets and alternation between units, including the absence of fixed arrangement. Preserve the observed organizational pattern. |
| S3.b | Adjacency and connectivity | Describe which objects are adjacent, touching, connected or separated; where connections occur; and which objects connectors join. Preserve connectivity and necessary separation. |
| S3.c | Containment and region separation | Describe inside/outside, surrounding, nesting, enclosure and separation relationships among objects or regions. Preserve their ordering and region structure. |
| S3.d | Overlap and continuity order | Describe visible truncation, interleaving, alternating occlusion or continuity where contours meet. Preserve these 2D relationships without inferring invisible physical 3D connections. |

**Scope:** One arrangement may involve multiple attributes without duplicating a requirement. For example, "small black quadrilaterals fill the gaps among four octagons" primarily describes S3.b; colour, size and quadrilateral silhouette belong to C2, S2 and S1 respectively. Distinguish the composition of an object from relationships among objects.

## 4. Colour mapping

### C1. Overall colour character

Describe the overall colour appearance. Distinguish changes in area coverage caused by structure from changes in colour values.

| ID | Generic rule | Reference facts and comparison requirements |
|---|---|---|
| C1.a | Overall lightness | Describe the dominant overall light/dark level. Preserve the lightness impression and explain whether a difference mainly arises from structural coverage changes. |
| C1.b | Dominant colours and warm/cool tendency | Describe dominant colour families and warm/cool tendencies in open terms. Preserve evidenced colours and tendencies; do not force a hue onto nearly achromatic content. |
| C1.c | Overall saturation | Describe how vivid, muted or nearly achromatic the image is overall. Preserve the saturation character. |

**Scope:** C1 concerns global properties; C2 concerns specific object colours. Do not mechanically duplicate all three C1 properties for every object. Record uncertainty due to exposure, display processing or render lighting. Do not conclude that an underlying basecolour parameter is wrong solely from 2D appearance.

### C2. Colour roles

Describe which objects, regions and details carry particular colours and how colour distinguishes their roles. Roles come from the image, not a fixed list such as brick and grout.

| ID | Generic rule | Reference facts and comparison requirements |
|---|---|---|
| C2.a | Object-to-colour assignment | Describe colours assigned to primary units, regions and details. Assign the corresponding colours to the correct objects and preserve their colour identity. |
| C2.b | Colour grouping | Describe whether objects of one type form different colour groups and how groups are assigned. Preserve grouping, including a nearly uniform group when present; multiple groups are not mandatory. |
| C2.c | Colour relationships between roles | Describe relative lightness order, colour similarity or separation, and contrast between roles. Preserve these relative relationships. |

**Scope:** C2.b concerns discrete colour groups and their assignment; C3.a concerns the degree of colour variation among objects of one type. Do not duplicate one fact as both requirements. If a role is missing, first record the organizational issue, then state whether its colour assignment can still be judged.

### C3. Colour variation

Describe variation among units of one type, within objects or across larger areas. Direction, shape and distribution of variation come from the reference. Near-uniform appearance can also be an explicit requirement.

| ID | Generic rule | Reference facts and comparison requirements |
|---|---|---|
| C3.a | Colour variation among units of one type | Describe the magnitude, range and pattern of colour variation among units of one type. Preserve that variation or near-uniformity. |
| C3.b | Colour variation within an object | Describe broad, gradual colour variation within a region or unit, including transition paths, direction and magnitude. Preserve this variation; centre-to-edge transitions are only one possible form. |
| C3.c | Colour variation across regions | Describe gradients or regional colour changes across multiple units or a large image area, including direction and extent. Preserve the observed large-scale variation. |

**Scope:** Recognizable local texture forms belong to T1 and their contrast against the surrounding base colour to T2. Broad, gradual base-colour variation belongs to C3. The boundary depends on inspection scale and visual role. Do not duplicate equivalent checks for one marking merely because it has both colour and shape.

## 5. Surface detail

### T1. Detail composition and scale

Describe the components and scale hierarchy of texture attached to a surface. Grains, fibres and curved markings are open examples, not a closed vocabulary.

| ID | Generic rule | Reference facts and comparison requirements |
|---|---|---|
| T1.a | Detail composition and presence | Describe recognizable details that jointly form the surface and regions that appear nearly smooth at the current scale. Preserve necessary detail without adding detail that materially changes the surface appearance. |
| T1.b | Detail morphology | Describe detail shape, extent, bending, edges and local constituent features in open terms. Preserve its morphological identity; merely having noise is insufficient. |
| T1.c | Detail scale and hierarchy | Describe detail size relative to its host region or the image frame, thickness ranges, multiple scales and differences between scale layers. Preserve the main scale hierarchy. |

**Scope:** The same visible shape may organize one image and be surface detail in another; do not permanently classify it by name. A host region may be the whole continuous surface, without closed units. Nearly smooth applies only within an evidenced region and inspection scale; it does not mean absolutely texture-free at microscopic scales.

### T2. Detail contrast and prominence

Describe the visibility of detail against its substrate and relative prominence among different details.

| ID | Generic rule | Reference facts and comparison requirements |
|---|---|---|
| T2.a | Local contrast | Describe lightness or colour contrast of detail against its nearby base colour. Preserve its visible strength without flattening or excessive amplification. |
| T2.b | Contrast hierarchy | Describe relative prominence and differences in contrast among detail types or scale layers. Preserve the dominant and subordinate relationships. |
| T2.c | Spatial variation of contrast | Describe contrast changes of one detail type across positions, regions or host regions. Preserve this variation or stability. |

**Scope:** Denser is not necessarily stronger. Count or coverage changes belong to T3. Distinguish weak detail from absent detail. If absence cannot be established, record insufficient evidence.

### T3. Detail distribution and host relationships

Describe where detail occurs, how much area it covers and its relationship to host regions, boundaries and other regions.

| ID | Generic rule | Reference facts and comparison requirements |
|---|---|---|
| T3.a | Region assignment and coverage | Describe the host regions or areas occupied by each detail type and scale, and regions where it is rare or absent. Preserve region assignment, including coverage across differently coloured regions. |
| T3.b | Density and spatial distribution | Describe sparsity, density, area coverage, clustering and positional variation within a specified host region. Preserve these distribution patterns at comparable scales. |
| T3.c | Orientation relative to the host region | Describe detail orientation and whether and how it turns with the host shape or local position. Preserve the orientation relationship; no dominant orientation can be a requirement. |
| T3.d | Boundary attachment and cross-boundary continuity | Describe attachment to edges, seams and corners, and whether detail terminates, crosses or continues at a boundary. Preserve the observed boundary behaviour. |

**Scope:** T3.a identifies the assigned region; T3.b describes distribution within that region. T3.d includes both attachment along boundaries and continuity across them, without requiring both in every image. If the host region or detail cannot be identified, do not force a judgment of its dependent relationships.

## 6. Turning generic rules into reference checks

1. Record inspection scope and scale. Distinguish texture-pattern matching from preserving specified instance positions and layout.
2. Summarize visible facts for all three layers in natural language and name repeatedly referenced objects.
3. Assign each fact to the appropriate rule as target, reference feature and property to preserve. A rule can yield multiple checks.
4. Check for omissions: small essential objects, continuous forms, near-uniformity and nearly smooth regions can all be requirements.
5. Explain applicability, inapplicability or insufficient evidence. Do not invent checks to fill every rule or treat unclear visibility as inapplicability.
6. Freeze reference facts and permitted variation before inspecting candidates. If a card error is discovered later, record the reason for a separately revised card version and apply that version consistently to all candidates; do not alter the card within candidate evaluation.
7. Compare each generated check using observations and differences, not by matching a predefined shape vocabulary.

If an observed property genuinely falls outside these dimensions, preserve the fact as an unclassified property. A new shape name usually supplies new content for an existing rule, not a new rule. These dimensions do not claim to cover every possible material.

This rubric does not define scores or aggregate outcomes. Reference-check generation and candidate-comparison quality require separate validation; documentation and examples do not establish reliability. Executable stages are reference-card.md and evaluate-candidate.md.
