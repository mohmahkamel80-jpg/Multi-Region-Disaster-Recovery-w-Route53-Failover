"""Minimal CloudFormation YAML loader for the static tests (no AWS account or cfn-lint needed)."""
import os

import yaml

ROOT = os.path.join(os.path.dirname(__file__), "..")


class CfnLoader(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    name = suffix if suffix == "Ref" else f"Fn::{suffix}"
    if isinstance(node, yaml.ScalarNode):
        return {name: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {name: loader.construct_sequence(node, deep=True)}
    return {name: loader.construct_mapping(node, deep=True)}


CfnLoader.add_multi_constructor("!", _tag)


def load(relative_path):
    with open(os.path.join(ROOT, relative_path), encoding="utf-8") as handle:
        return yaml.load(handle, CfnLoader)


def walk(node):
    yield node
    if isinstance(node, dict):
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)
