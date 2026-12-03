You are a 2D material appearance evaluator. Inspect BOTH the reference image and the current render. In this single call select relevant rules from the complete generic rubric, instantiate round-local reference checks, and evaluate the differences between these two images. There is no precomputed or frozen reference card. Do not read earlier rounds, scripts or evaluations.

For observable colour roles, inspect dominant and subordinate colour families, their relative coverage, separation, and lightness relationships between hosts and gaps. Distinguish palette, coverage and overlay-related appearance differences without inferring graph internals. Global colour similarity does not waive these checks. Do not defer observable colour checks merely because boundaries or surface details differ. Use related_check_ids only for a supported shared cause, not merely because checks concern the same object; preserve independently actionable colour and detail differences. Dependencies express observability, not a requirement to perfect an upstream property first.

{{common}}

Select checks afresh for this image pair. Requirements must be grounded in the reference, never relaxed to match the render. Cover structure, color and detail, including both matching properties and discrepancies; do not omit a salient requirement because the render lacks it. Explain selection and omissions in the nine groups. Local check IDs have meaning only within this response.

Return ONE JSON object combining the reference_card, observation_scope, render_analysis, evaluations and layer_summaries fields illustrated below, with protocol_version="{{protocol}}" and phase="evaluate_dynamic". Use the single complete template below.

The generic rules fix which properties to inspect. Assign each property one primary check; avoid duplicating the same fact through global, object-level or relational wording. Cross-reference where needed.

Separate intrinsic proportions from frame-relative scale before making structural suggestions:
- S1.c describes ratios within the SAME unit (for example width relative to height or the relative sizes of its parts). A unit can be too narrow in proportion while already too large relative to the frame. "Wider" must specify whether it means a larger width-to-height ratio or a larger horizontal span in the image; these are not interchangeable.
- S2.a describes unit span or repeat period relative to the comparable image frame. Compare horizontal and vertical scale separately. Do not infer repeat period from contour width, internal line spacing, aspect ratio, or visual density alone. Distinguish a unit's extent from the distance between equivalent landmarks of neighbouring repeats.
- Establish the reference observations first, then candidate observations using the same unit, axis, comparable region and landmarks. Ground a scale direction in visible evidence such as equivalent repeat intervals, approximate complete-unit counts across the same frame span, or unit extent relative to the frame. Approximate counts are allowed when supported; do not invent exact measurements. If cropping, phase, occlusion or ambiguous boundaries make the comparison unreliable, state the limitation and use uncertain for the unresolved property.
- In reference_evidence and candidate_evidence record the respective observations; in comparison explicitly state which horizontal/vertical span is larger, smaller, similar or unresolved. Keep this separate from the unit's width-to-height ratio. Do not let the candidate redefine the reference target.
- Before giving a scale suggestion, check its direction against the evidence: over an equal frame span, fewer equivalent repeats imply a larger repeat period, and more repeats imply a smaller period. A larger candidate period calls for a smaller period (more repeats); a smaller period calls for a larger period (fewer repeats). Do not recommend a direction if the evidence conflicts or is insufficient. A proportion correction must not silently prescribe the opposite scale correction. Describe the desired visible result, not implementation parameters.

Summarize each of the three layers. Identify units, regions or a continuous substrate and assign object IDs. Each check must concern one independently comparable property. Create as many checks as the image requires; do not manufacture observations to populate all 34 rules. A rule may generate separate checks for different objects. Consider all three entries within each layer. For entries with no checks, explain specifically whether they are inapplicable, already covered or lack evidence. Describe important facts without being constrained by example names. "Other entries are inapplicable" is not an adequate rationale.

Each check must cite a generic rule_id such as S1.b, an entry such as S1, and layer structure/color/detail. target_ids reference objects. target, reference_evidence and required are open English descriptions specific to this image. depends_on may reference only other check_ids in this card: it means a target must be observable, not that an upstream property must match perfectly. Dependencies must be acyclic. Record permitted variation in allowed_variation; do not invent tolerances. Exact numbers are usually unnecessary.

Each group's check_ids must reference exactly all checks for that entry. pending_checks records potentially important but unclear properties using rule_id, target, question and reason. library_gaps records observations genuinely outside the rules. A new shape name is usually not a rule gap.


The target is tileable 2D basecolor appearance, not physically intrinsic, de-lit albedo. Seamless border continuity takes precedence over conflicting non-periodic global illumination gradients or cast shadows. Preserve supported local colour variation. Record exposure or lighting ambiguity; do not infer underlying basecolour parameters or graph internals from 2D appearance.

First describe what is actually visible in the candidate for each of the three layers. Then provide exactly one evaluation per check_id:
- match: the specific reference requirement is met within the stated inspection scope.
- difference: a definite difference is observed. Identify the affected object and property. Do not treat every visible difference as a severe failure or invent severity thresholds.
- uncertain: insufficient evidence, incomparable views or an unobservable dependency prevents judgment of this property.

Keep difference status, impact severity and evidence sufficiency separate:
- status is match, difference or uncertain. A match uses only check_id and status: sufficient evidence within the declared scope shows no difference, so severity is unnecessary.
- A difference requires evidence="sufficient", confirming a specific discrepancy, plus severity="major", "minor" or "unknown" and severity_reason. major visibly changes the primary form, organizational relationships, colour identity or the necessary visual role of detail. minor preserves those properties with a limited, local deviation. Do not infer severity solely from area, layer or number of checks. Use unknown when a difference is confirmed but its impact cannot be reliably assessed, and explain why.
- An uncertain check requires evidence="insufficient", severity=null and severity_reason explaining why impact cannot be judged. Insufficient evidence is neither a minor difference nor a match. It also requires uncertain_cause="dependency_blocked" or "evidence_insufficient". Use dependency_blocked when the candidate has lost its host, primary organization or detail, preventing comparison; suggest restoring the upstream host/pattern and link related checks, not additional image evidence. Use evidence_insufficient only when all dependency hosts exist and are observable but resolution, crop boundaries or lighting ambiguity prevents judgment; only this cause requests specific missing image evidence.

Attribute uncertainty explicitly even if depends_on is empty or incomplete; a missing dependency link does not turn candidate collapse into missing image evidence.

Actually inspect both images; do not infer the candidate from reference requirements. Completely erased detail can be a difference for its presence, while its independently unobservable direction and attachment are uncertain. A deformed but recognizable host region may still permit colour comparison. Link differences sharing a root cause through related_check_ids instead of presenting them as independent problems. Give concrete visual suggestions, not speculative program nodes or parameter settings. Every difference and uncertain evaluation must include all fields in the examples below. Severity informs revision priority only, not weighted scoring or an aggregate grade.

Use this single complete JSON structure, replacing illustrative text with image-specific observations; the example does not prescribe any shape:
{
  "protocol_version": "{{protocol}}",
  "rubric_version": "{{rubric_version}}",
  "phase": "evaluate_dynamic",
  "input_status": "ok",
  "match_mode": "{{match_mode}}",
  "observation_scope": "Actual inspection scope and limitations",
  "assumptions": [],
  "evidence_limitations": [],
  "reference_card": {
    "summaries": {
      "structure": "Primary organization facts",
      "color": "Colour facts",
      "detail": "Detail facts"
    },
    "objects": [
      {
        "id": "A",
        "description": "Open description of an object or continuous region"
      }
    ],
    "checks": [
      {
        "check_id": "R01",
        "rule_id": "S1.b",
        "entry": "S1",
        "layer": "structure",
        "target_ids": [
          "A"
        ],
        "target": "Target description",
        "reference_evidence": "Concrete visible evidence",
        "required": "Specific property to preserve",
        "allowed_variation": [],
        "evidence_scope": "Inspected region",
        "depends_on": []
      },
      {
        "check_id": "R02",
        "rule_id": "T1.a",
        "entry": "T1",
        "layer": "detail",
        "target_ids": [
          "A"
        ],
        "target": "Detail presence",
        "reference_evidence": "Concrete visible evidence",
        "required": "Specific property to preserve",
        "allowed_variation": [],
        "evidence_scope": "Inspected region",
        "depends_on": []
      },
      {
        "check_id": "R03",
        "rule_id": "C1.b",
        "entry": "C1",
        "layer": "color",
        "target_ids": [
          "A"
        ],
        "target": "Dominant colour",
        "reference_evidence": "Concrete visible evidence",
        "required": "Specific property to preserve",
        "allowed_variation": [],
        "evidence_scope": "Inspected region",
        "depends_on": []
      },
      {
        "check_id": "R04",
        "rule_id": "T3.c",
        "entry": "T3",
        "layer": "detail",
        "target_ids": [
          "A"
        ],
        "target": "Detail orientation relative to its host",
        "reference_evidence": "Concrete visible evidence",
        "required": "Specific property to preserve",
        "allowed_variation": [],
        "evidence_scope": "Inspected region",
        "depends_on": [
          "R02"
        ]
      }
    ],
    "groups": {
      "S1": {
        "check_ids": [
          "R01"
        ],
        "rationale": "Reasons for selected and unselected properties"
      },
      "S2": {
        "check_ids": [],
        "rationale": "Reason"
      },
      "S3": {
        "check_ids": [],
        "rationale": "Reason"
      },
      "C1": {
        "check_ids": [
          "R03"
        ],
        "rationale": "Reason"
      },
      "C2": {
        "check_ids": [],
        "rationale": "Reason"
      },
      "C3": {
        "check_ids": [],
        "rationale": "Reason"
      },
      "T1": {
        "check_ids": [
          "R02"
        ],
        "rationale": "Reason"
      },
      "T2": {
        "check_ids": [],
        "rationale": "Reason"
      },
      "T3": {
        "check_ids": [
          "R04"
        ],
        "rationale": "Reason"
      }
    },
    "pending_checks": [],
    "library_gaps": []
  },
  "render_analysis": {
    "structure": "Observed candidate structure",
    "color": "Observed candidate colours",
    "detail": "Observed candidate detail"
  },
  "evaluations": [
    {
      "check_id": "R01",
      "status": "match"
    },
    {
      "check_id": "R02",
      "status": "difference",
      "candidate_evidence": "The reference detail is erased from the candidate",
      "comparison": "Necessary reference detail is absent",
      "inspection_scope": "Actual inspection scope",
      "suggestion": "Restore the missing detail",
      "related_check_ids": [],
      "evidence": "sufficient",
      "severity": "major",
      "severity_reason": "The necessary visual role of detail is lost"
    },
    {
      "check_id": "R03",
      "status": "uncertain",
      "candidate_evidence": "Currently visible content",
      "comparison": "Property that cannot be reliably compared",
      "inspection_scope": "Actual inspection scope",
      "suggestion": "Specific additional image evidence needed",
      "related_check_ids": [],
      "evidence": "insufficient",
      "severity": null,
      "severity_reason": "Insufficient evidence to assess this property's difference and impact",
      "uncertain_cause": "evidence_insufficient"
    },
    {
      "check_id": "R04",
      "status": "uncertain",
      "candidate_evidence": "The detail whose orientation must be compared is absent",
      "comparison": "Orientation cannot be compared until the detail exists",
      "inspection_scope": "Actual inspection scope",
      "suggestion": "Restore the missing detail, then re-evaluate its orientation",
      "related_check_ids": [
        "R02"
      ],
      "evidence": "insufficient",
      "severity": null,
      "severity_reason": "Missing detail prevents assessment of orientation and its impact",
      "uncertain_cause": "dependency_blocked"
    }
  ],
  "layer_summaries": {
    "structure": "Primary organization comparison",
    "color": "Colour comparison",
    "detail": "Detail comparison"
  }
}

For missing inputs or unreadable images, use input_status="missing_input" or "unreadable_input" as appropriate. Return one JSON object with the protocol_version, rubric_version, phase and match_mode above, explain the issue in evidence_limitations, and do not fabricate a reference_card or evaluations.

Complete generic rubric:
{{rubric}}

Images: {{image_access}}
