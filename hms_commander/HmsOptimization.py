"""Create and compute single-target HEC-HMS 4.13 and 4.14 Simplex trials."""

import math
import re
import time
import warnings
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Union

import numpy as np
import pandas as pd

from ._parsing import HmsFileParser
from ._run_lock import OutputLock, remaining
from .Decorators import log_call
from .dss import DssCore, HmsDss
from .dss.catalog import parse_pathname
from .HmsCalibration import HmsCalibration
from .HmsJython import HmsJython


# Allow for single-precision DSS values when comparing points with XML values.
_SPAN_TOL = 1e-6


def _name(name):
    if not re.fullmatch(r"[\w-][\w -]*", name) or name.endswith(" "):
        raise ValueError(f"Invalid trial name {name!r}")
    return name


def _component(project, content, kind, name):
    fields = HmsFileParser.parse_blocks(content, "(?m)^" + kind)[name]
    return project.parent / next(
        v for k, v in fields.items() if k.lower() == "filename"
    )


def _outputs(project, name):
    folder = project.parent
    return folder / f"{name}.log", folder / f"{name}.dss", folder / "results" / f"OPT_{name}.results"


def _check_outputs(project, name, project_name, info):
    folder = project.parent
    outputs = _outputs(project, name)
    for path in outputs:
        if path.exists() or path.is_symlink():
            raise FileExistsError(path)
    reserved = {project.stem.casefold(), project_name.casefold()}
    destinations = {path.resolve() for path in outputs}
    for run_file in folder.glob("*.run"):
        runs = HmsFileParser.parse_blocks(HmsFileParser.read_file(run_file), "(?m)^Run")
        reserved.update(run.casefold() for run in runs)
        for fields in runs.values():
            for key in ("Log File", "DSS File"):
                if fields.get(key) and (folder / fields[key]).resolve() in destinations:
                    raise ValueError(f"Trial overlaps a simulation run {key}")
    if name.casefold() in reserved or (
        info.get("DSS File Name") and (folder / info["DSS File Name"]).resolve() in destinations
    ):
        raise ValueError("Choose a trial name distinct from the project and its runs")


def _finite(value):
    if value is None or not math.isfinite(float(value)):
        raise ValueError(f"Missing or nonfinite optimization value {value!r}")
    return float(value)


def _coordinate_identity(node, variable, label, trial_name):
    """Verify one explicitly free variable and its DSS evaluation record."""
    if node.get("locked") != "false":
        raise ValueError(f"{label} is locked or has unknown lock status")
    required = (
        "ElementName",
        "InitialValue",
        "EvaluationValueRecord",
        "EvaluationValueRecord/DssPathname",
    )
    if any(len(node.findall(key)) != 1 for key in required):
        raise ValueError(f"Missing or ambiguous variable metadata for {label}")
    element = (variable["element"] or "").strip().upper()
    parameter = variable["parameter"].strip().upper()
    path = variable["pathname"].upper()
    DssCore._check_pathname_format(path)
    parts = parse_pathname(path)
    if (
        not element
        or not parameter
        or parts["B"] != element
        or not re.fullmatch(r"EVALUATION-.+", parts["C"])
        or parts["C"] == "EVALUATION-UNDEFINED"
        or parts["F"] != "OPT:" + trial_name.upper()
    ):
        raise ValueError(f"Mismatched variable identity for {label}")
    return (element, parameter), path


def _normalized_history(root, summary, history):
    """Check the XML identities and saved ordinates before forming vectors."""
    variables = summary["variables"]
    nodes = root.findall(".//OptimizationVariable")
    if len(nodes) != len(variables) or len(variables) < 2:
        raise ValueError("Expected one set of at least two Simplex variables")
    if len(root.findall("AnalysisName")) != 1 or not summary["name"]:
        raise ValueError("Expected one optimization analysis name")
    sources = [node.findall("EvaluationValueRecord/DssFileName") for node in nodes]
    if any(sources) and (
        any(len(source) != 1 or not source[0].text for source in sources)
        or len({source[0].text for source in sources}) != 1
    ):
        raise ValueError("Expected variable histories from one DSS file")
    fields = {"record", "pathname", "ordinate", "value"}
    if (
        not isinstance(history, pd.DataFrame)
        or not history.columns.is_unique
        or not fields.issubset(history.columns)
    ):
        raise ValueError("Expected unique record, pathname, ordinate and value columns")
    labels = [f"variable_{i}" for i in range(len(variables))]
    if not history["record"].isin([*labels, "objective"]).all():
        raise ValueError("Unexpected evaluation history record")

    columns, resolution = [], []
    single_precision = True
    paths = {(summary["objective_pathname"] or "").upper()}
    identities = set()
    for label, node, var in zip(labels, nodes, variables, strict=True):
        identity, path = _coordinate_identity(node, var, label, summary["name"])
        if identity in identities or path in paths:
            raise ValueError(f"Duplicate variable identity or pathname for {label}")
        identities.add(identity)
        paths.add(path)
        low, high = var["minimum"], var["maximum"]
        if (
            low is None
            or high is None
            or not math.isfinite(high - low)
            or not (low < high and low <= var["initial"] <= high)
        ):
            raise ValueError(f"Invalid bounds or initial value for {label}")

        curve = history.loc[history["record"] == label]
        if curve.empty or not curve["pathname"].eq(var["pathname"]).fillna(False).all():
            raise ValueError(f"Missing or mismatched history pathname for {label}")
        if any(curve[key].dtype.kind not in "iuf" for key in ("ordinate", "value")):
            raise ValueError(f"Expected numeric ordinates and values for {label}")
        x = curve["ordinate"].to_numpy(dtype=float, na_value=np.nan)
        y = curve["value"].to_numpy(dtype=float, na_value=np.nan)
        if (columns and len(x) != len(columns[0])) or not np.array_equal(
            x, np.arange(1, len(x) + 1)
        ):
            raise ValueError(
                f"Expected aligned consecutive ordinates from 1 for {label}"
            )
        if not DssCore._valid_value_mask(y).all():
            raise ValueError(f"Missing or nonfinite parameter value for {label}")
        if np.all(y == y[0]):
            raise ValueError(f"Constant parameter history for {label}")
        # Bound the rounding error in each stored coordinate before scaling.
        saved = y.astype(np.float32)
        single_precision &= np.array_equal(saved.astype(float), y)
        error = np.abs(np.spacing(saved).astype(float)) / 2
        resolution.append(error / (high - low))
        if abs(y[0] - var["initial"]) > max(error[0], _SPAN_TOL * (high - low)):
            raise ValueError(f"History does not match the initial value for {label}")
        columns.append((y - low) / (high - low))

    points = np.column_stack(columns)
    if len(points) < len(variables) + 1:
        raise ValueError("Too few saved points to check the starting simplex")
    if len(points) not in (summary["evaluations"], summary["evaluations"] - 1):
        raise ValueError("Saved point count is inconsistent with the evaluation count")
    if not np.isfinite(points).all():
        raise ValueError("Nonfinite normalized parameter values")
    resolution = np.column_stack(resolution)
    low = np.array([v["minimum"] for v in variables])
    span = np.array([v["maximum"] for v in variables]) - low
    retained = [
        np.array([float(v) for v in node.text.split(",")]) for node in root.findall("Search/Simplex/Point")
    ]
    # Some real HMS runs omit one retained vertex from the saved history.
    targets = retained or [np.array([v["final"] for v in variables])]
    matches = sum(
        bool(np.any(np.all(
            np.abs(points - (target - low) / span) <= np.maximum(_SPAN_TOL, resolution),
            axis=1,
        )))
        for target in targets
    )
    if matches <= len(targets) // 2:
        raise ValueError("History does not match retained or final XML parameter vectors")
    # A higher-precision table can resolve differences below a float32 step.
    if not single_precision:
        resolution.fill(0)
    return points, resolution, matches if retained else None


def _affine_rank(points, rtol, resolution):
    """Return centered numerical rank and the smallest/largest singular value."""
    offsets = points - points[0]
    singular = np.linalg.svd(offsets - offsets.mean(axis=0), compute_uv=False)
    # Centering cannot increase the Frobenius bound on storage error.
    cutoff = max(rtol * singular[0], np.linalg.norm(resolution))
    rank = int(np.count_nonzero(singular > cutoff))
    ratio = float(singular[-1] / singular[0]) if singular[0] else None
    return rank, ratio


def _variables(parameters, basin):
    elements = HmsFileParser.parse_blocks(
        HmsFileParser.read_file(basin),
        "(?m)^(?:Subbasin|Reach|Reservoir|Junction|Diversion|Source|Sink)",
    )
    seen = set()
    fractions = []
    lines = []
    for item in parameters:
        element, category, parameter, initial, low, high = item
        for text in (element, category, parameter):
            if not text.strip() or not text.isprintable() or text != text.strip():
                raise ValueError(f"Invalid optimization field {text!r}")
        if element not in elements:
            raise ValueError(f"Unknown optimization element {element!r}")
        methods = {
            "Loss Rate": "LossRate",
            "Transform": "Transform",
            "Baseflow": "Baseflow",
            "Channel Route": "Route",
        }
        if category not in methods or methods[category] not in elements[element]:
            raise ValueError(f"Unsupported method category {category!r} on {element}")
        if parameter not in elements[element]:
            raise ValueError(f"Missing basin parameter {parameter!r} on {element}")
        key = (element.casefold(), category.casefold(), parameter.casefold())
        if key in seen:
            raise ValueError(f"Duplicate variable {element} / {parameter}")
        seen.add(key)
        if not all(math.isfinite(x) for x in (initial, low, high)) or not (
            low < high and low <= initial <= high
        ):
            raise ValueError(
                f"Invalid bounds or initial value for {element} / {parameter}"
            )
        fractions.append((initial - low) / (high - low))
        lines.extend(
            [
                "Optimization Variable:",
                f"     Target Name: {element}",
                f"     Method Category: {category}",
                f"     Parameter Name: {parameter}",
                "     Instance: 0",
                f"     Initial Value: {float(initial)}",
                f"     Minimum Constraint: {float(low)}",
                f"     Maximum Constraint: {float(high)}",
                "     Locked: No",
                "End Optimization Variable:",
                "",
            ]
        )
    if len(seen) < 2:
        raise ValueError("Simplex requires at least two variables")
    if len(fractions) == 2 and abs(fractions[0] - fractions[1]) <= _SPAN_TOL:
        warnings.warn(
            "Equal normalized starts can produce a collinear Simplex with the "
            "lower and upper corners. Choose a different initial fraction for "
            "one parameter if physically appropriate, then check the saved rank.",
            UserWarning,
            stacklevel=3,
        )
    return lines


class HmsOptimization:
    """Run native optimization trials in a working copy of an HMS project."""

    @staticmethod
    @log_call
    def create_trial(
        project_file: Union[str, Path],
        run_name: str,
        trial_name: str,
        element_name: str,
        parameters: list[tuple[str, str, str, float, float, float]],
        *,
        gmt_offset_ms: int,
        max_iterations: int = 100,
    ) -> Path:
        """Create a peak-weighted RMS error trial for an existing simulation run.

        Args:
            project_file: HEC-HMS 4.13 and 4.14 project file.
            run_name: Run supplying the basin, meteorology and control window.
            trial_name: New analysis name, distinct from existing outputs.
            element_name: Target with an assigned observed hydrograph.
            parameters: Tuples of element, category, HMS parameter, initial,
                minimum and maximum. Use existing basin keys for instance zero
                in Loss Rate, Transform, Baseflow or Channel Route. HMS verifies
                that the selected method can optimize the requested key.
            gmt_offset_ms: Standard time offset from GMT in milliseconds.
            max_iterations: Simplex iteration limit.

        Returns:
            New optimizer definition path. For two variables, equal initial
            fractions of the allowed spans trigger a warning. The supplied
            values are preserved.
        """
        project = Path(project_file)
        name = _name(trial_name)
        if not isinstance(gmt_offset_ms, int) or abs(gmt_offset_ms) > 14 * 3600000:
            raise ValueError("GMT offset must be within 14 hours in milliseconds")
        if (
            type(max_iterations) is not int
            or max_iterations < 10
            or type(gmt_offset_ms) is not int
        ):
            raise ValueError(
                "Use an integer iteration limit of at least 10 and an integer GMT offset"
            )
        content = HmsFileParser.read_file(project)
        project_name, info = next(iter(HmsFileParser.parse_blocks(content, "(?m)^Project").items()))
        version = info["Version"]
        if version not in ("4.13", "4.14"):
            raise ValueError("Trial creation supports HEC-HMS 4.13 and 4.14 projects")
        runs = HmsFileParser.read_file(project.with_suffix(".run"))
        run_blocks = HmsFileParser.parse_blocks(runs, "(?m)^Run")
        run = run_blocks[run_name]
        basin = _component(project, content, "Basin", run["Basin"])
        if element_name not in HmsCalibration.get_observed_gages(basin):
            raise ValueError(f"No observed hydrograph assigned to {element_name}")
        control = _component(project, content, "Control", run["Control"])
        times = HmsFileParser.parse_blocks(HmsFileParser.read_file(control), "Control")[
            run["Control"]
        ]
        window = [
            f"     {key}: {times[key]}"
            for key in ("Start Date", "Start Time", "End Date", "End Time")
        ]
        # 4.14 stores the scoring window on a separate objective target.
        target = f"     Target Element Name: {element_name}"
        objective = [target, "     Objective Type: Flow Error"]
        scoring_window = window
        targets = []
        if version == "4.14":
            objective = [
                "     Objective Type: Flow Error",
                "     Objective Search Type: Single Search",
            ]
            scoring_window = []
            targets = [
                "Objective Target:",
                target,
                "     Target Number: 1",
                *(f"     Target {line.strip()}" for line in window),
                "End Objective Target:",
                "",
            ]
        lines = [
            f"Optimization Analysis: {name}",
            f"     Version: {version}",
            f"     Log File: {name}.log",
            f"     DSS File: {name}.dss",
            f"     Basin Model Name: {run['Basin']}",
            f"     Met Model Name: {run['Precip']}",
            f"     Time Zone GMT Offset: {gmt_offset_ms}",
            *window,
            f"     Time Interval: {times['Time Interval']}",
            "     Time-Series Output: Save All",
            "     Goal Type: Minimize",
            *objective,
            "",
            "Search Method: Simplex",
            "     Search Tolerance: 0.0001",
            f"     Maximum Iterations: {max_iterations}",
            "     Tolerance Type: Absolute",
            "End Search Method:",
            "",
            "Objective Function: Peak-Weighted RMS Error",
            "     Data Transformation: None",
            *scoring_window,
            "     Percent Missing Allowed:",
            "End Objective Function:",
            "",
            *targets,
            *_variables(parameters, basin),
            f"End Optimization Analysis: {name}",
            "",
        ]
        _check_outputs(project, name, project_name, info)
        path = project.parent / "optimizer" / f"{name}.optim"
        path.parent.mkdir(exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:
            stream.write("\n".join(lines))
        return path

    @staticmethod
    @log_call
    def compute_trial(
        project_file: Union[str, Path],
        trial_name: str,
        hms_exe_path: Union[str, Path],
        timeout: int = 3600,
        *,
        check_geometry: bool = True,
    ) -> dict:
        """Compute a fresh trial using the installed HMS runtime.

        Args:
            project_file: Project file in a writable working copy.
            trial_name: Existing optimization analysis name.
            hms_exe_path: HMS installation folder or executable.
            timeout: Execution limit in seconds.
            check_geometry: Read the saved DSS coordinates and check search
                rank. Set False for XML-only results without a DSS backend.

        Returns:
            Parsed results including the raw HMS convergence flag, geometry
            diagnostics and eligible_for_replay. Eligibility requires convergence,
            full history rank and a retained point within all bounds. Skipping
            the check leaves geometry and eligibility unset (None).
        """
        project = Path(project_file).resolve(strict=True)
        runtime = Path(hms_exe_path).resolve()
        installed = HmsJython._get_hms_version(
            runtime.parent if runtime.is_file() else runtime
        )
        version = ".".join(map(str, installed[:2]))
        if version not in ("4.13", "4.14"):
            raise ValueError("Use an HEC-HMS 4.13 or 4.14 installation")
        name = _name(trial_name)
        definition = project.parent / "optimizer" / f"{name}.optim"
        if not definition.is_file():
            raise FileNotFoundError(definition)
        deadline = time.monotonic() + timeout
        log, dss, result = _outputs(project, name)
        result.parent.mkdir(exist_ok=True)
        with OutputLock([log, dss, result], deadline, f"trial {name}"):
            text = HmsFileParser.read_file(definition)
            header = text.partition("Search Method:")[0]
            for field, expected in (
                ("Optimization Analysis", name),
                ("Log File", log.name),
                ("DSS File", dss.name),
            ):
                values = re.findall(rf"(?im)^[ \t]*{field}:[ \t]*(.*)$", text)
                if [value.strip() for value in values] != [expected]:
                    raise ValueError(f"Expected one {field}: {expected}")
            if HmsFileParser._parse_attribute_block(header).get("Version") != version:
                raise ValueError("Trial and installed HMS versions must match")
            projects = HmsFileParser.parse_blocks(
                HmsFileParser.read_file(project), "(?m)^Project"
            )
            if len(projects) != 1:
                raise ValueError("Expected exactly one HMS project")
            project_name, info = next(iter(projects.items()))
            if info.get("Version") != version:
                raise ValueError("Project, trial and installed HMS versions must match")
            _check_outputs(project, name, project_name, info)
            for met in project.parent.glob("*.met"):
                if re.search(r"(?m)^[ \t]*Depth:[ \t]*0(?:\.0*)?[ \t]*$", HmsFileParser.read_file(met)):
                    raise ValueError(f"Resolve zero Depth in {met.name} before opening in HMS")
            script = (
                "from hms.model import JythonHms\n"
                f"JythonHms.OpenProject(u{project_name!a}, u{str(project.parent)!a})\n"
                f"JythonHms.ComputeTrial(u{name!a})\nJythonHms.Exit(0)\n"
            )
            ok, out, err = HmsJython.execute_script(script, runtime, timeout=remaining(deadline))
            if not ok or not result.is_file():
                raise RuntimeError(
                    f"Trial {name} did not produce fresh results. {out[-1500:]} {err[:500]}"
                )
            summary = HmsOptimization.read_results(result)
            if summary["name"] != name:
                raise ValueError("Unexpected optimization analysis name")
            summary["geometry"] = None
            summary["eligible_for_replay"] = None
            if check_geometry:
                if not dss.is_file():
                    raise FileNotFoundError(dss)
                history = HmsOptimization.get_history(result, dss)
                geometry = HmsOptimization.check_simplex_geometry(result, history)
                summary["geometry"] = geometry
                summary["eligible_for_replay"] = geometry["eligible_for_replay"]
                if geometry["rank_deficient"]:
                    warnings.warn(
                        "Rank-deficient Simplex history. Repeat with independent "
                        "starting directions before ranking this result.",
                        UserWarning,
                        stacklevel=2,
                    )
            return summary

    @staticmethod
    @log_call
    def read_results(results_file: Union[str, Path]) -> dict:
        """Read a final HMS 4.13 or 4.14 Simplex results file.

        Args:
            results_file: Optimization results XML path.

        Returns:
            Search counts, convergence, reported objective, parameter values
            and the best retained simplex point in parameter order. The raw
            reported_objective can describe a different evaluation from final.
            Replay the retained values before ranking trials. near_bound marks
            a retained value within 1% of the allowed range of either bound.
            Check in_bounds before replay. Both flags are None when the
            retained point or either bound is unavailable.

        Raises:
            ValueError: The result contains multiple searches or targets,
                or does not describe a final Simplex search.
        """
        return HmsOptimization._parse_results(ET.parse(results_file).getroot())

    @staticmethod
    def _parse_results(root):
        searches = root.findall("Search")
        if len(searches) > 1:
            raise ValueError("Expected exactly one Search in Simplex results")
        if (
            root.tag != "OptimizationResults"
            or root.get("status") != "Final"
            or not searches
            or searches[0].get("type") != "Simplex"
        ):
            raise ValueError("Expected final HMS Simplex results")
        search = searches[0]
        variables = []
        targets = search.findall("ObjectiveTarget")
        if len(targets) > 1:
            raise ValueError("Only single-target optimization results are supported")
        # HMS 4.14 moved the variables to the root and the score into Search.
        container = root if targets else search
        reported = (
            targets[0].findtext("FinalValue")
            if targets
            else root.findtext("Objective/FinalValue")
        )
        if not reported:
            raise ValueError("Missing final objective value")
        for var in container.findall("OptimizationVariable"):
            record = var.findtext("EvaluationValueRecord/DssPathname", "")
            label = var.get("displayString", "")
            if "EVALUATION-Undefined" in record or label.startswith("Could not find"):
                raise ValueError(
                    f"HMS did not recognize an optimization variable: {label}"
                )
            variables.append(
                {
                    "element": var.findtext("ElementName"),
                    "parameter": label,
                    "pathname": record,
                    "minimum": _finite(var.get("minConstraint"))
                    if "minConstraint" in var.attrib
                    else None,
                    "maximum": _finite(var.get("maxConstraint"))
                    if "maxConstraint" in var.attrib
                    else None,
                    "units": var.get("units"),
                    "initial": _finite(var.findtext("InitialValue")),
                    "final": _finite(var.findtext("FinalValue")),
                    "last": _finite(var.findtext("LastValue")),
                }
            )
        if not variables:
            raise ValueError("No optimization variables in results")
        points = []
        for point in search.findall("Simplex/Point"):
            values = [float(v) for v in point.text.split(",")]
            score = float(point.attrib["value"])
            if len(values) != len(variables) or not all(
                map(math.isfinite, [score, *values])
            ):
                raise ValueError("Invalid simplex point")
            points.append({"objective": score, "values": values})
        goal = root.find("Objective").attrib["goal"]
        choose = {"Minimize": min, "Maximize": max}[goal]
        best = choose(points, key=lambda p: p["objective"], default=None)
        for i, variable in enumerate(variables):
            low, high = variable["minimum"], variable["maximum"]
            variable["in_bounds"] = None
            variable["near_bound"] = None
            if best and low is not None and high is not None:
                value = best["values"][i]
                variable["near_bound"] = min(value - low, high - value) <= 0.01 * (
                    high - low
                )
                variable["in_bounds"] = low <= value <= high
        target = targets[0] if targets else root.find("Objective")
        return {
            "objective_pathname": target.findtext("EvaluationValueRecord/DssPathname"),
            "name": root.findtext("AnalysisName"),
            "converged": search.get("converged") == "true",
            "iterations": int(search.attrib["numberIterations"]),
            "evaluations": int(search.attrib["numberEvaluations"]),
            "goal": goal,
            "reported_objective": _finite(reported),
            "variables": variables,
            "best_retained": best,
        }

    @staticmethod
    @log_call
    def get_history(
        results_file: Union[str, Path], dss_file: Union[str, Path]
    ) -> pd.DataFrame:
        """Read each saved evaluation curve without aligning unequal histories.

        Args:
            results_file: Final optimization XML identifying the DSS records.
            dss_file: Matching trial DSS file.

        Returns:
            Long table of record identifier, pathname, ordinate and value.
            Ordinates are local to each record. They need not be iteration numbers.
        """
        summary = HmsOptimization.read_results(results_file)
        records = [("objective", summary["objective_pathname"])]
        records.extend(
            (f"variable_{i}", var["pathname"])
            for i, var in enumerate(summary["variables"])
        )
        frames = []
        for label, path in records:
            if not path:
                raise ValueError(f"No evaluation pathname for {label}")
            curve = HmsDss.read_paired_data(dss_file, path)
            if curve is None:
                raise ValueError(f"No evaluation history for {path}")
            frames.append(
                pd.DataFrame(
                    {
                        "record": label,
                        "pathname": path,
                        "ordinate": curve["x_values"],
                        "value": curve["y_values"],
                    }
                )
            )
        return pd.concat(frames, ignore_index=True)

    @staticmethod
    @log_call
    def check_simplex_geometry(
        results_file: Union[str, Path],
        history: pd.DataFrame,
        *,
        rank_rtol: float = 1e-6,
    ) -> dict:
        """Check the dimension spanned by saved Simplex parameter vectors.

        Normalize each coordinate as (value - minimum) / (maximum - minimum)
        without clipping. Check the first n + 1 points and the entire history for n
        variables. These checks describe the saved points only. Interpret them
        separately from solver convergence and any physical constraints.

        Args:
            results_file: Final HEC-HMS 4.13 or 4.14 Simplex results XML.
            history: Matching get_history table with record, pathname, ordinate
                and value columns. Supply each variable's original consecutive
                ordinates starting at 1. Objective rows are optional and ignored.
                The first vector must match the XML initial values within 1e-6
                of each allowed span or half a float32 spacing, whichever is
                larger. A majority of retained XML vectors must match, or the
                final vector when none are retained. Supported histories contain as many points
                as reported evaluations or one fewer.
            rank_rtol: Relative rank tolerance between 0 and 1, exclusive.
                Count singular values of the centered normalized points above
                this fraction of the largest and above the single-precision
                storage error bound for each matrix.

        Returns:
            A dictionary with n_variables, n_points, normalized_spans (maximum
            minus minimum of each normalized coordinate in XML order), and
            n_outside_bounds counting points beyond a bound by more than 1e-6
            of the range. rank, rank_deficient and singular_value_ratio
            (smallest divided by largest) describe all points. The start_ keys
            describe the first n + 1 points. A zero spread gives a ratio of None.
            start_area is the normalized triangle area for two variables and
            None otherwise. retained_matches counts matching XML vertices
            or is None for the final-vector fallback. eligible_for_replay
            requires convergence, full history rank and an in-bounds retained
            point. rank_rtol, iterations, evaluations and converged
            record the tolerance and solver metadata.

        Raises:
            ValueError: A variable is locked, constant or ambiguous, bounds or
                histories are missing or inconsistent, or rank_rtol is invalid.

        Example:
            >>> from hms_commander import HmsOptimization
            >>> xml = "results/OPT_Fit.results"
            >>> history = HmsOptimization.get_history(xml, "Fit.dss")
            >>> checks = HmsOptimization.check_simplex_geometry(xml, history)
        """
        rank_rtol = _finite(rank_rtol)
        if not 0 < rank_rtol < 1:
            raise ValueError("rank_rtol must be between 0 and 1, exclusive")
        root = ET.parse(Path(results_file)).getroot()
        summary = HmsOptimization._parse_results(root)
        points, resolution, matches = _normalized_history(root, summary, history)
        n_points, n_variables = points.shape
        start = points[: n_variables + 1]
        start_rank, start_ratio = _affine_rank(start, rank_rtol, resolution[:len(start)])
        rank, ratio = _affine_rank(points, rank_rtol, resolution)
        tolerance = np.maximum(_SPAN_TOL, resolution)
        outside = (points < -tolerance) | (points > 1 + tolerance)
        area = None
        if n_variables == 2:
            area = float(abs(np.linalg.det(start[1:] - start[0])) / 2)
        return {
            "n_variables": n_variables,
            "n_points": n_points,
            "retained_matches": matches,
            "normalized_spans": np.ptp(points, axis=0).tolist(),
            "n_outside_bounds": int(outside.any(axis=1).sum()),
            "rank_rtol": rank_rtol,
            "rank": rank,
            "rank_deficient": rank < n_variables,
            "eligible_for_replay": (
                summary["converged"] and rank == n_variables
                and summary["best_retained"] is not None
                and all(v["in_bounds"] is True for v in summary["variables"])
            ),
            "singular_value_ratio": ratio,
            "start_rank": start_rank,
            "start_rank_deficient": start_rank < n_variables,
            "start_singular_value_ratio": start_ratio,
            "start_area": area,
            "iterations": summary["iterations"],
            "evaluations": summary["evaluations"],
            "converged": summary["converged"],
        }
