---
title: 'hms-commander: An inspectable Python API for reproducible HEC-HMS hydrologic automation'
tags:
  - Python
  - HEC-HMS
  - hydrology
  - rainfall-runoff modeling
  - design storms
  - reproducible workflows
authors:
  - name: William M. Katzenmeyer
    orcid: 0009-0009-3288-8204
    corresponding: true
    affiliation: 1
affiliations:
  - name: CLB Engineering Corporation, United States
    index: 1
date: 11 December 2026
bibliography: paper.bib
---

# Summary

The Hydrologic Engineering Center's Hydrologic Modeling System (HEC-HMS)
simulates precipitation-runoff processes in dendritic watersheds and is widely
used for flood studies in the United States [@feldman2000; @hechmsum].
`hms-commander` [@hmscommander] is an independent, open-source, MIT-licensed Python library
(not affiliated with, endorsed by, or supported by HEC or the U.S. Army Corps of Engineers)
that makes HEC-HMS work scriptable while the ordinary HEC-HMS project remains
the engineering record. It inventories a project into pandas tables
[@mckinney2010], reads and edits basin, meteorologic, control, gage, and run
files through static methods, generates design-storm hyetographs, executes
HEC-HMS headlessly through its Jython scripting interface, and returns
hydrographs and peak-flow summaries from HEC-DSS output. Version 0.6.1 (plus
post-0.6.1 verification updates on `main` ahead of the next release, noted
below) requires Python 3.11.5 or later. Every automated change can still be opened
and reviewed in the HEC-HMS desktop interface. Model selection, parameter
suitability, and interpretation remain the responsibility of a qualified
practitioner.

# Statement of need

HEC-HMS is free, well documented, and mature, but its workflows are centred
on a desktop interface. A routine study can require dozens of related runs:
design storms at several durations and return periods, areal reduction of
point rainfall, sensitivity sweeps over loss and routing parameters, and
before-and-after comparisons. Done by hand, each edit is difficult to audit
and repeat. HEC-HMS includes a Jython scripting interface [@hechmsum], but it
runs inside the HEC-HMS Java runtime, depends on the installed version, and
offers no tabular view of a project or its results.

Three practical needs motivate `hms-commander`. First, design-storm and areal
reduction factor (ARF) studies need transparent generation of NOAA Atlas 14,
TP-40, and NRCS hyetographs [@bonnin2006; @hershfield1961; @nrcs1986] so that
depth, temporal pattern, and areal scaling can be varied one at a time.
Second, many effective models in public archives were built in HEC-HMS 3.x and
must be opened, upgraded, and compared in 4.x without silent changes. Third,
new watersheds increasingly begin from a digital elevation model, so
practitioners need a reproducible, reviewable path from TauDEM delineation
[@tarboton1997] to an initial HEC-HMS project.

# State of the field

Several open-source tools automate hydrologic models from Python.
`pywatershed` [@pywatershed] re-implements the USGS Precipitation-Runoff
Modeling System in Python, and `RavenPy` [@ravenpy] drives the Raven
framework [@craig2020]; both target their own model engines rather than
existing HEC-HMS projects. `pyswmm` [@mcdonnell2020] provides step-wise
control of EPA SWMM for urban drainage. HEC's built-in Jython scripting runs
computations and changes selected parameters inside HEC-HMS, but it does not
expose project contents as data tables. `ras-commander`
[@rascommander], by the same author, provides a comparable API for HEC-RAS,
and HEC-Commander [@heccommander] earlier demonstrated headless HEC-HMS
execution from notebooks. `hms-commander` fills the remaining gap: one
inspectable API over the lifecycle of an existing HEC-HMS project, from
inventory and editing to execution, result extraction, and hand-off to
hydraulic models.

# Software architecture and core capabilities

The library has four layers (Figure \ref{fig:architecture}). In the *project
and parser* layer, `HmsPrj` and `init_hms_project()` build DataFrames for
basins, subbasins, meteorologic models, control specifications, runs, and
gages, and `schemas.py` publishes their column contracts. `HmsBasin`,
`HmsMet`, `HmsControl`, `HmsGage`, and `HmsRun` are static classes that read
and edit the corresponding text files; for example,
`HmsBasin.set_all_loss_parameters` applies batch edits and
`HmsBasin.get_upstream_network` traverses the reach network. `HmsSqlite` reads
HEC-HMS 4.x spatial databases.

The *storm, ARF, and watershed* layer contains `Atlas14Storm`,
`FrequencyStorm`, and `ScsTypeStorm` hyetograph generators,
`HmsMet.update_tp40_to_atlas14`, and `HmsArf`, which builds depth-area
reduction tables and scales meteorologic depths through `HmsArf.apply_arf`.
`HmsTauDEM.run_standard_delineation` drives TauDEM tools, and
`HmsBasinBuilder.bootstrap_taudem_atlas14_project` assembles a basin,
geometry database, Atlas 14 frequency storm, control, and run from the
delineation. This scaffolding is explicitly experimental: it produces a
starting project for engineering review, not a calibrated model.

The *execution and results* layer runs models through `HmsCmdr.compute_run`
and `HmsCmdr.compute_parallel`, which use `HmsJython` to generate and run
scripts for HEC-HMS 3.3 to 3.5 and 4.4.1 or later. `HmsOutput` parses compute
logs, including version-upgrade messages. `HmsDss.read_timeseries` and
`HmsDss.get_catalog` read HEC-DSS output, and `HmsResults` summarises peaks,
volumes, and run-to-run differences. The *reproducible artifacts* layer
consists of example projects from `HmsExamples` and `HmsM3Model`, executable
notebooks, and the test suite.

![The four `hms-commander` layers. Native HEC-HMS project files remain the engineering record, and HEC-HMS remains the reference solver.\label{fig:architecture}](figures/architecture.png)

Static methods with explicit inputs keep each operation inspectable, and
edits are written to the native HEC-HMS text files rather than to a separate
model format. On x64 Windows and
Linux the default installation includes `taudem-fast`, a GPL-3.0 Rust port of
TauDEM that `hms-commander` runs only as a separate executable and never
imports.

# Quality control, testing, and reproducibility

The repository contains 47 pytest modules with 825 test functions (expanding to
1,417 parametrized test cases when all optional extras are installed, of which
1,291 run offline; optional-dependency modules skip automatically when extras
such as native DSS or geospatial packages are absent). Markers separate offline
cases from opt-in tiers that need HEC-HMS, Java, or network access. The
`Tests` workflow (`.github/workflows/tests.yml`, added on `main` post-0.6.1) runs the offline cases on
Ubuntu and Windows with Python 3.11 and 3.12, and the test configuration
refuses every network connection in that mode. The `Atlas14Storm`,
`FrequencyStorm`, and `ScsTypeStorm` generators are checked against
incremental precipitation computed by HEC-HMS 4.13 to within 0.001 inch.
`HmsRoundTripValidator.roundtrip_open_save_close` lets HEC-HMS open and save a
cloned project and compares selected core project files after normalization, so
that semantic rewrites within those core files are detected and classified. A further test keeps this paper
consistent with the code: every class and method it names must exist in the
package.

Recent post-0.6.1 verification work on `main` (slated for the next release)
illustrates the approach. `HmsBasinBuilder.compute_safe_muskingum_steps` now uses exact rational
arithmetic to choose a Muskingum sub-reach count in the HEC-HMS range of 1 to
100 for which all three routing coefficients are non-negative [@cunge1969]; a
previously fixed count of five could route a rising inflow to a negative
outflow. `HmsArf.lookup_arf_from_dar` is now continuous at the first positive
point of a depth-area curve. Thirty-two curated top-level example notebooks
[@kluyver2016] use public projects so that readers can repeat each workflow.

# Research and engineering applications

`hms-commander` supports studies in which many internally consistent HEC-HMS
runs must be generated and compared. `HmsM3Model` catalogs 42 public HEC-HMS
3.x projects for 22 Houston-area watersheds from a public regional model
archive, and `HmsExamples` extracts the sample projects installed with
HEC-HMS, a USGS ScienceBase validation dataset for an urban watershed
[@shephard2020], and FEMA estimated Base Flood Elevation deliveries. Together
they support reproducible 3.x-to-4.x migration and design-storm sensitivity
studies. A Spring Creek (Springfield, Illinois) benchmark runs from a USGS
gauge through USGS basin and HyRiver watershed-boundary queries
[@chegini2021], TauDEM delineation, watershed verification, and project
scaffolding to a live HEC-HMS computation. `HmsAorc` prepares historical
precipitation from the Analysis of Record for Calibration [@fall2023] as
gridded HEC-DSS input. Hydrographs extracted by `HmsResults` and `HmsDss`
provide inflow boundary conditions for coupled HEC-HMS to HEC-RAS workflows
with `ras-commander`. The scripting approach behind both libraries was
presented to floodplain managers at the 2024 conference of the Association of
State Floodplain Managers [@katzenmeyer2024].

# AI usage disclosure

Large language model coding assistants, principally Anthropic Claude through
Claude Code and OpenAI models through Codex, were used under the author's
direction for code drafting, refactoring, documentation, test generation, and
review. Model versions changed over the development period and were not
recorded for every contribution. Changes are accepted through the same pytest
suite and continuous integration as other contributions. Anthropic Claude
Sonnet 5.5 drafted this manuscript from an audit of the repository. The
author leads development and maintains the project, made the architecture and
design decisions, reviewed the changes, and reviewed, fact-checked, and
approved all text.

# Acknowledgements

The author thanks CLB Engineering Corporation for supporting development, and
Mallory Rodrigue and the other repository contributors for code contributions. The
U.S. Army Corps of Engineers Hydrologic Engineering Center makes HEC-HMS, its
documentation, and its example projects publicly available, and David
Tarboton created TauDEM. No external research grant funded this work.

# References
