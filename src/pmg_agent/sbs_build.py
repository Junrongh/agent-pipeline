"""Helpers imported by agent-authored build.py scripts in the pysbs backend.

The build-material command sets PMG_SBS_OUTPUT and PMG_SBS_PACKAGES before running
the script; these helpers keep scripts free of absolute paths.
"""
import fnmatch
import json
import os
from pathlib import Path

DEFAULT_RECORD = 'PMG_EXPOSED_DEFAULT '
SBS_VERSION = '1.1.0.202502'


def expose_parameter(doc, graph, node, identifier, default):
    """Bind a library input, set its graph default, and declare it for post-save validation."""
    from pysbs import sbscommon, sbsenum

    if isinstance(default, tuple):
        default = list(default)
    record = json.dumps({'graph': graph.mIdentifier, 'parameter': identifier, 'expected': default},
                        ensure_ascii=True, allow_nan=False)
    if not graph.exposeAsInputParameter(doc, node, identifier):
        raise ValueError(f'Cannot expose {identifier}')
    parameter = graph.getInputParameter(identifier)
    widget = parameter.mWidget
    # Older library sliders can omit the optional widget default. PySBS's setter
    # updates an existing option; dropdowns store their default in the option map.
    if widget.mName != 'dropdownlist' and widget.getOption(sbsenum.WidgetOptionEnum.DEFAULT) is None:
        widget.mOptions = [*widget.getOptions(), sbscommon.SBSOption(aName='default')]
    parameter.setDefaultValue(default)
    print(DEFAULT_RECORD + record, flush=True)


def output_path():
    """Absolute path the script must save its SBS to."""
    return os.environ['PMG_SBS_OUTPUT']


def packages_dir():
    """Library packages pysbs can parse; sbs:// URIs resolve here."""
    return Path(os.environ['PMG_SBS_PACKAGES'])


def new_context():
    from pysbs import context
    ctx = context.Context()
    ctx.getUrlAliasMgr().setAliasAbsPath(aAliasName='sbs', aAbsPath=str(packages_dir()))
    return ctx


def new_document(graph_identifier='material'):
    """Return (context, document, graph) for a new SBS saved to output_path()."""
    from pysbs import sbsgenerator
    ctx = new_context()
    document = sbsgenerator.createSBSDocument(ctx, aFileAbsPath=output_path(),
                                              aGraphIdentifier=graph_identifier)
    document.mFormatVersion = SBS_VERSION
    document.mUpdaterVersion = SBS_VERSION
    return ctx, document, document.getSBSGraph(graph_identifier)


def list_libraries(pattern='*'):
    """Library package names (without .sbs) matching a glob, e.g. '*brick*'."""
    return sorted(path.stem for path in packages_dir().glob('*.sbs')
                  if fnmatch.fnmatch(path.stem.lower(), pattern.lower()))


def describe_library(name):
    """Graphs of sbs://<name>.sbs with parameter bounds, image inputs and outputs, as text."""
    from pysbs import sbsenum, substance
    document = substance.SBSDocument(new_context(), str(packages_dir() / f'{name}.sbs'))
    document.parseDoc()
    types = {value: key for key, value in vars(sbsenum.ParamTypeEnum).items() if isinstance(value, int)}
    lines = []
    for graph in document.getSBSGraphList():
        lines.append(f'sbs://{name}.sbs/{graph.mIdentifier}')
        for parameter in graph.getInputParameters():
            default = parameter.getDefaultValue() if hasattr(parameter, 'getDefaultValue') else None
            lines.append(f'  param {parameter.mIdentifier}: {types.get(parameter.getType(), parameter.getType())} = {default}')
            if parameter.mWidget is not None and parameter.mWidget.mName == 'slider':
                lines.append(f'    slider min={parameter.getMinValue()}, max={parameter.getMaxValue()}, clamp={parameter.getClamp()}')
        for image in graph.getInputImages():
            lines.append(f'  image input {image.mIdentifier}')
        for output in graph.getGraphOutputs():
            lines.append(f'  output {output.mIdentifier}')
    return '\n'.join(lines)
