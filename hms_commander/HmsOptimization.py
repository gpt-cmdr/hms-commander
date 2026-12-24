"""Create and compute single-target HEC-HMS 4.13 and 4.14 Simplex trials."""

import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Union

from ._parsing import HmsFileParser
from .Decorators import log_call
from .HmsCalibration import HmsCalibration
from .HmsJython import HmsJython


def _name(name):
    if not re.fullmatch(r"[\w-][\w -]*", name) or name.endswith(" "):
        raise ValueError(f"Invalid trial name {name!r}")
    return name


def _component(project, content, kind, name):
    fields = HmsFileParser.parse_blocks(content, "(?m)^" + kind)[name]
    return project.parent / next(
        v for k, v in fields.items() if k.lower() == "filename"
    )


def _variables(parameters):
    seen = set()
    lines = []
    for item in parameters:
        element, category, parameter, initial, low, high = item
        for text in (element, category, parameter):
            if not text.strip() or not text.isprintable() or text != text.strip():
                raise ValueError(f"Invalid optimization field {text!r}")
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
                minimum and maximum. Only instance zero is supported.
            gmt_offset_ms: Standard time offset from GMT in milliseconds.
            max_iterations: Simplex iteration limit.

        Returns:
            New optimizer definition path.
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
        info = next(iter(HmsFileParser.parse_blocks(content, "(?m)^Project").values()))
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
            *_variables(parameters),
            f"End Optimization Analysis: {name}",
            "",
        ]
        if name.casefold() in {item.casefold() for item in (project.stem, *run_blocks)}:
            raise ValueError(
                "Choose a trial name distinct from the project and its runs"
            )
        path = project.parent / "optimizer" / f"{name}.optim"
        for output in (
            project.parent / f"{name}.dss",
            project.parent / "results" / f"OPT_{name}.results",
        ):
            if output.exists():
                raise FileExistsError(output)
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
    ) -> dict:
        """Compute a fresh trial using the installed HMS runtime.

        Args:
            project_file: Project file in a writable working copy.
            trial_name: Existing optimization analysis name.
            hms_exe_path: HMS installation folder or executable.
            timeout: Execution limit in seconds.

        Returns:
            Parsed results including the convergence flag.
        """
        project = Path(project_file).resolve(strict=True)
        runtime = Path(hms_exe_path)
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
        header = HmsFileParser.read_file(definition).partition("Search Method:")[0]
        if HmsFileParser._parse_attribute_block(header).get("Version") != version:
            raise ValueError("Trial and installed HMS versions must match")
        result = project.parent / "results" / f"OPT_{name}.results"
        if (project.parent / f"{name}.dss").exists():
            raise FileExistsError(project.parent / f"{name}.dss")
        if result.exists():
            raise FileExistsError(result)
        script = (
            "from hms.model import JythonHms\n"
            f"JythonHms.OpenProject(u{project.stem!a}, u{str(project.parent)!a})\n"
            f"JythonHms.ComputeTrial(u{name!a})\nJythonHms.Exit(0)\n"
        )
        ok, out, err = HmsJython.execute_script(script, hms_exe_path, timeout=timeout)
        if not ok or not result.is_file():
            raise RuntimeError(
                f"Trial {name} did not produce fresh results. {out[-1500:]} {err[:500]}"
            )
        summary = HmsOptimization.read_results(result)
        if summary["name"] != name:
            raise ValueError("Unexpected optimization analysis name")
        return summary

    @staticmethod
    @log_call
    def read_results(results_file: Union[str, Path]) -> dict:
        """Read a final HMS 4.13 or 4.14 Simplex results file.

        Args:
            results_file: Optimization results XML path.

        Returns:
            Search counts, convergence, reported objective, parameter values
            and the best retained simplex point in parameter order.
        """
        root = ET.parse(results_file).getroot()
        search = root.find("Search")
        if (
            root.tag != "OptimizationResults"
            or root.get("status") != "Final"
            or search is None
            or search.get("type") != "Simplex"
        ):
            raise ValueError("Expected final HMS Simplex results")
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
                    "units": var.get("units"),
                    "initial": float(var.findtext("InitialValue")),
                    "final": float(var.findtext("FinalValue")),
                    "last": float(var.findtext("LastValue")),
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
        return {
            "name": root.findtext("AnalysisName"),
            "converged": search.get("converged") == "true",
            "iterations": int(search.attrib["numberIterations"]),
            "evaluations": int(search.attrib["numberEvaluations"]),
            "goal": goal,
            "reported_objective": float(reported),
            "variables": variables,
            "best_retained": choose(points, key=lambda p: p["objective"], default=None),
        }
