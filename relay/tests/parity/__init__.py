"""Parity checks for the notebook redesign: one check per feature row (bench/notebook-feature-map.md), run in Chrome
against a hub started and seeded here. Not collected by pytest (they need a browser): run them by hand,

    python3 -m relay.tests.parity.shell

Each PR of the redesign adds the checks for the rows it touches; a row's check must pass in that PR."""
