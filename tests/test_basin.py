"""Tests for HmsBasin — the largest and most complex module."""

import importlib
from pathlib import Path

import pandas as pd
import pytest

from hms_commander.HmsBasin import HmsBasin
from hms_commander.HmsExamples import HmsExamples
from hms_commander.HmsPrj import HmsPrj


# ---------------------------------------------------------------------------
# get_subbasins
# ---------------------------------------------------------------------------

class TestGetSubbasins:
    def test_count_131(self, basin_path_33):
        df = HmsBasin.get_subbasins(basin_path_33)
        assert len(df) == 131

    def test_returns_dataframe(self, basin_path_33):
        df = HmsBasin.get_subbasins(basin_path_33)
        assert isinstance(df, pd.DataFrame)

    def test_has_required_columns(self, basin_path_33):
        df = HmsBasin.get_subbasins(basin_path_33)
        for col in ["name", "area", "downstream", "loss_method", "transform_method"]:
            assert col in df.columns

    def test_a100a_area(self, basin_path_33):
        df = HmsBasin.get_subbasins(basin_path_33)
        a100a = df[df["name"] == "A100A"]
        assert len(a100a) == 1
        assert abs(a100a.iloc[0]["area"] - 3.213) < 0.001

    def test_a100a_loss_method(self, basin_path_33):
        df = HmsBasin.get_subbasins(basin_path_33)
        a100a = df[df["name"] == "A100A"]
        assert a100a.iloc[0]["loss_method"] == "Green and Ampt"

    def test_a100a_downstream(self, basin_path_33):
        df = HmsBasin.get_subbasins(basin_path_33)
        a100a = df[df["name"] == "A100A"]
        assert a100a.iloc[0]["downstream"] == "A1000000_2494_J"


# ---------------------------------------------------------------------------
# get_junctions
# ---------------------------------------------------------------------------

class TestGetJunctions:
    def test_returns_dataframe(self, basin_path_33):
        df = HmsBasin.get_junctions(basin_path_33)
        assert isinstance(df, pd.DataFrame)
        assert len(df) > 0

    def test_has_downstream(self, basin_path_33):
        df = HmsBasin.get_junctions(basin_path_33)
        assert "downstream" in df.columns


# ---------------------------------------------------------------------------
# get_reaches
# ---------------------------------------------------------------------------

class TestGetReaches:
    def test_count_94(self, basin_path_33):
        df = HmsBasin.get_reaches(basin_path_33)
        assert len(df) == 94

    def test_has_route_method(self, basin_path_33):
        df = HmsBasin.get_reaches(basin_path_33)
        assert "route_method" in df.columns


# ---------------------------------------------------------------------------
# get_diversions
# ---------------------------------------------------------------------------

class TestGetDiversions:
    def test_returns_dataframe(self, basin_path_33):
        df = HmsBasin.get_diversions(basin_path_33)
        assert isinstance(df, pd.DataFrame)


# ---------------------------------------------------------------------------
# get_loss_parameters
# ---------------------------------------------------------------------------

class TestGetLossParameters:
    def test_returns_dict(self, basin_path_33):
        params = HmsBasin.get_loss_parameters(basin_path_33, "A100A")
        assert isinstance(params, dict)

    def test_known_values(self, basin_path_33):
        params = HmsBasin.get_loss_parameters(basin_path_33, "A100A")
        assert params["method"] == "Green and Ampt"

    def test_nonexistent_raises(self, basin_path_33):
        with pytest.raises(ValueError):
            HmsBasin.get_loss_parameters(basin_path_33, "NONEXISTENT_SUB")


# ---------------------------------------------------------------------------
# get_transform_parameters
# ---------------------------------------------------------------------------

class TestGetTransformParameters:
    def test_clark_method(self, basin_path_33):
        params = HmsBasin.get_transform_parameters(basin_path_33, "A100A")
        assert params["method"] == "Clark"

    def test_tc_sc_values(self, basin_path_33):
        params = HmsBasin.get_transform_parameters(basin_path_33, "A100A")
        assert abs(params["time_of_concentration"] - 1.06) < 0.01
        assert abs(params["storage_coefficient"] - 14.86) < 0.01


# ---------------------------------------------------------------------------
# Batch getters (get_all_*)
# ---------------------------------------------------------------------------

class TestBatchGetters:
    def test_all_loss_shape(self, basin_path_33):
        df = HmsBasin.get_all_loss_parameters(basin_path_33)
        assert isinstance(df, pd.DataFrame)
        assert len(df) == 131
        assert "name" in df.columns

    def test_all_transform_shape(self, basin_path_33):
        df = HmsBasin.get_all_transform_parameters(basin_path_33)
        assert len(df) == 131
        assert "name" in df.columns

    def test_all_baseflow_shape(self, basin_path_33):
        df = HmsBasin.get_all_baseflow_parameters(basin_path_33)
        assert isinstance(df, pd.DataFrame)
        assert "name" in df.columns

    def test_all_routing_shape(self, basin_path_33):
        df = HmsBasin.get_all_routing_parameters(basin_path_33)
        assert isinstance(df, pd.DataFrame)
        assert len(df) == 94
        assert "name" in df.columns


# ---------------------------------------------------------------------------
# Batch setters (set_all_*)
# ---------------------------------------------------------------------------

class TestBatchSetters:
    def test_idempotent_write(self, tmp_basin):
        """Reading then writing the same data should not corrupt the file."""
        df = HmsBasin.get_all_loss_parameters(tmp_basin)
        result = HmsBasin.set_all_loss_parameters(tmp_basin, df, create_backup=False)
        assert result["elements_modified"] >= 0

        # Verify file still parses correctly
        df2 = HmsBasin.get_all_loss_parameters(tmp_basin)
        assert len(df2) == len(df)

    def test_modify_and_verify(self, tmp_basin):
        """Modify a parameter and read it back."""
        df = HmsBasin.get_all_transform_parameters(tmp_basin)
        # Find A100A and modify Tc
        idx = df[df["name"] == "A100A"].index[0]
        df.at[idx, "time_of_concentration"] = 99.99
        HmsBasin.set_all_transform_parameters(tmp_basin, df, create_backup=False)

        # Read back
        df2 = HmsBasin.get_all_transform_parameters(tmp_basin)
        a100a = df2[df2["name"] == "A100A"].iloc[0]
        assert abs(a100a["time_of_concentration"] - 99.99) < 0.01

    def test_nan_values_skipped(self, tmp_basin):
        """NaN values should be skipped, not written."""
        df = HmsBasin.get_all_loss_parameters(tmp_basin)
        # NaN values already exist in the df for non-applicable params
        result = HmsBasin.set_all_loss_parameters(tmp_basin, df, create_backup=False)
        # Should complete without error
        assert "elements_modified" in result


# ---------------------------------------------------------------------------
# CSV roundtrip
# ---------------------------------------------------------------------------

class TestCsvRoundtrip:
    def test_export_creates_file(self, tmp_basin, tmp_path):
        csv_path = tmp_path / "params.csv"
        result = HmsBasin.export_parameters_csv(tmp_basin, csv_path)
        assert result.exists()

    def test_import_roundtrip(self, tmp_basin, tmp_path):
        csv_path = tmp_path / "params.csv"
        HmsBasin.export_parameters_csv(tmp_basin, csv_path)
        # Import should succeed
        result = HmsBasin.import_parameters_csv(tmp_basin, csv_path, create_backup=False)
        assert isinstance(result, dict)

    def test_import_missing_file_raises(self, tmp_basin, tmp_path):
        with pytest.raises((FileNotFoundError, ValueError, OSError)):
            HmsBasin.import_parameters_csv(
                tmp_basin, tmp_path / "nonexistent.csv"
            )

    def test_import_preserves_numeric_element_names(self, tmp_path):
        basin_path = tmp_path / "numeric_names.basin"
        basin_path.write_text(
            "\n".join([
                "Basin: NumericNames",
                "     Unit System: English",
                "End:",
                "",
                "Subbasin: 113",
                "     Area: 1.0",
                "     Downstream: Outlet",
                "     LossRate: Initial and Constant",
                "     Percent Impervious Area: 0.0",
                "     Initial Loss: 1.3",
                "     Constant Rate: 0.05",
                "End:",
                "",
            ]),
            encoding="utf-8",
        )
        csv_path = tmp_path / "loss.csv"
        csv_path.write_text(
            "\n".join([
                "# HMS Basin Parameters - loss",
                "param_type,name,initial_loss",
                "loss,113,2.0",
                "",
            ]),
            encoding="utf-8",
        )

        result = HmsBasin.import_parameters_csv(
            basin_path,
            csv_path,
            create_backup=False,
        )

        assert result["loss"]["elements_modified"] == 1
        assert result["loss"]["parameters_changed"] == 1
        loss_df = HmsBasin.get_all_loss_parameters(basin_path)
        assert loss_df.loc[loss_df["name"] == "113", "initial_loss"].iloc[0] == 2.0


# ---------------------------------------------------------------------------
# set_loss_parameters (single element)
# ---------------------------------------------------------------------------

class TestSetLossParameters:
    @pytest.mark.requires_hms
    @pytest.mark.parametrize("project,filename,name,rate", [
        ("castro", "Castro_1.basin", "Subbasin-3", 0.14),
        ("tenk", "Tenk_1.basin", "86", 0.2),
    ])
    def test_constant_loss_rate_in_samples(self, tmp_path, project, filename, name, rate):
        if "4.13" not in HmsExamples.detect_installed_versions():
            pytest.skip("Requires the HEC-HMS 4.13 sample projects")
        folder = HmsExamples.extract_project(project, version="4.13", output_path=tmp_path)
        basin = folder / filename
        before = basin.read_text(encoding="utf-8")
        assert HmsBasin.get_loss_parameters(basin, name)["constant_rate"] == rate
        assert HmsBasin.set_loss_parameters(str(basin), name, constant_rate=0.25) is True
        assert basin.read_text(encoding="utf-8") == before.replace(
            f"Constant Loss Rate: {rate}", "Constant Loss Rate: 0.25", 1
        )
        assert HmsBasin.get_loss_parameters(basin, name)["constant_rate"] == 0.25
        rows = HmsPrj().initialize(folder).subbasin_df
        selected = rows[(rows["name"] == name) & (rows["source_file"] == str(basin))]
        assert selected["constant_rate"].item() == 0.25

    @pytest.fixture
    def rate_basin(self, tmp_basin):
        # Change only the loss sections of two subbasins in the A100 sample.
        from hms_commander._parsing import HmsFileParser

        text = HmsFileParser.read_file(tmp_basin)
        for name, rate in (("A100A", "Constant Loss Rate: 0.2"),
                           ("A100B", "Constant Rate: 0.0400")):
            match, _, body, _ = HmsFileParser.find_block(text, "Subbasin", name)
            start = body.index("     LossRate:")
            end = body.index("     Transform:", start)
            loss = f"     LossRate: Initial+Constant\n     Initial Loss: 0.1\n     {rate}\n\n"
            text = HmsFileParser.replace_block(text, match, body[:start] + loss + body[end:])
        HmsFileParser.write_file(tmp_basin, text)
        return tmp_basin

    def test_rate_key_per_subbasin(self, rate_basin):
        basin = rate_basin
        before = basin.read_bytes()
        assert HmsBasin.set_loss_parameters(basin, "A100B", constant_rate=0.04) is True
        assert basin.read_bytes() == before
        assert HmsBasin.set_loss_parameters(basin, "A100A", constant_rate=0.3) is True
        assert HmsBasin.set_loss_parameters(basin, "A100B", constant_rate=0) is True
        assert HmsBasin.get_loss_parameters(basin, "A100B")["constant_rate"] == 0
        rates = HmsBasin.get_all_loss_parameters(basin)[["name", "constant_rate"]]
        rates = rates.dropna(subset=["constant_rate"])
        assert rates.set_index("name")["constant_rate"].to_dict() == {"A100A": 0.3, "A100B": 0}
        rates["constant_rate"] = [0.25, 0.05]
        result = HmsBasin.set_all_loss_parameters(basin, rates, create_backup=False)
        assert result["parameters_changed"] == result["elements_modified"] == 2
        assert not result["warnings"]
        after = basin.read_bytes()
        assert after == before.replace(b"Constant Loss Rate: 0.2", b"Constant Loss Rate: 0.25").replace(
            b"Constant Rate: 0.0400", b"Constant Rate: 0.05"
        )
        assert HmsBasin.get_loss_parameters(basin, "A100A")["constant_rate"] == 0.25
        again = HmsBasin.set_all_loss_parameters(basin, rates, create_backup=False)
        assert again["parameters_changed"] == 0
        assert not again["warnings"]
        assert basin.read_bytes() == after

    @pytest.mark.parametrize("rate_lines", [
        "",
        "     Constant Loss Rate:\n",
        "     Constant Rate: 0.1\n     Constant Loss Rate: 0.2\n",
        "     Constant Loss Rate: 0.1\n     Constant Loss Rate: 0.2\n",
    ])
    def test_unusable_rate_skips_bulk_and_rejects_single_edit(self, rate_basin, rate_lines):
        basin = rate_basin
        text = basin.read_text(encoding="utf-8")
        basin.write_text(text.replace("     Constant Loss Rate: 0.2\n", rate_lines), encoding="utf-8")
        before = basin.read_bytes()
        with pytest.raises(ValueError, match="A100A"):
            HmsBasin.set_loss_parameters(basin, "A100A", constant_rate=0.25)
        assert basin.read_bytes() == before
        rates = pd.DataFrame([{"name": "A100A", "constant_rate": 0.25}])
        result = HmsBasin.set_all_loss_parameters(basin, rates, create_backup=False)
        assert result["parameters_changed"] == result["elements_modified"] == 0
        assert result["warnings"]
        assert basin.read_bytes() == before

    @pytest.mark.parametrize("rate", [float("inf"), float("-inf"), "inf"])
    def test_bulk_skips_nonfinite_rate(self, rate_basin, rate):
        before = rate_basin.read_bytes()
        rates = pd.DataFrame([{"name": "A100A", "constant_rate": rate}])
        result = HmsBasin.set_all_loss_parameters(rate_basin, rates, create_backup=False)
        assert result["parameters_changed"] == result["elements_modified"] == 0
        assert any("finite" in warning for warning in result["warnings"])
        assert rate_basin.read_bytes() == before

    @pytest.mark.parametrize("updates", [
        {"constant_rate": 0.25},
        {"percent_impervious": 50, "curve_number": 80},
    ])
    def test_missing_loss_parameter_leaves_file_unchanged(self, tmp_basin, updates):
        before = tmp_basin.read_bytes()
        with pytest.raises(ValueError, match="A100A"):
            HmsBasin.set_loss_parameters(tmp_basin, "A100A", **updates)
        assert tmp_basin.read_bytes() == before

    def test_modify_and_readback(self, tmp_basin):
        HmsBasin.set_loss_parameters(
            tmp_basin, "A100A", percent_impervious=50.0
        )
        params = HmsBasin.get_loss_parameters(tmp_basin, "A100A")
        assert "percent_impervious" in params
        assert abs(params["percent_impervious"] - 50.0) < 0.01

    def test_preserves_other_subbasins(self, tmp_basin):
        HmsBasin.set_loss_parameters(
            tmp_basin, "A100A", percent_impervious=50.0
        )
        # A100B should be unchanged
        params_b = HmsBasin.get_loss_parameters(tmp_basin, "A100B")
        assert params_b["method"] == "Green and Ampt"


# ---------------------------------------------------------------------------
# clone_basin
# ---------------------------------------------------------------------------

class TestCloneBasin:
    def test_clone_preserves_elements_without_project_context(self, tmp_basin, monkeypatch):
        prj_module = importlib.import_module("hms_commander.HmsPrj")
        monkeypatch.setattr(prj_module, "hms", None)

        clone_path = HmsBasin.clone_basin(tmp_basin, "A100_CLONE")

        assert isinstance(clone_path, Path)
        df_orig = HmsBasin.get_subbasins(tmp_basin)
        df_clone = HmsBasin.get_subbasins(clone_path)
        assert len(df_clone) == len(df_orig)

    def test_clone_independent_modification_without_project_context(self, tmp_basin, monkeypatch):
        """Modifying a clone should not affect the original."""
        prj_module = importlib.import_module("hms_commander.HmsPrj")
        monkeypatch.setattr(prj_module, "hms", None)

        clone_path = HmsBasin.clone_basin(tmp_basin, "A100_CLONE2")
        HmsBasin.set_loss_parameters(clone_path, "A100A", percent_impervious=99.0)
        orig_params = HmsBasin.get_loss_parameters(tmp_basin, "A100A")
        # Original should be unchanged
        assert orig_params["method"] == "Green and Ampt"

    def test_clone_registers_basin_in_initialized_project(self, tmp_project):
        hms_project = HmsPrj().initialize(tmp_project)

        clone_path = HmsBasin.clone_basin(
            "A100_1PCT",
            "A100_CLONE_REGISTERED",
            hms_object=hms_project,
        )

        assert isinstance(clone_path, Path)
        assert clone_path.exists()
        assert "A100_CLONE_REGISTERED" in hms_project.basin_df["name"].tolist()
        project_text = (tmp_project / "A1000000.hms").read_text(encoding="utf-8")
        assert "Basin: A100_CLONE_REGISTERED" in project_text
        assert "Filename: A100_CLONE_REGISTERED.basin" in project_text
        assert "Basin File: A100_CLONE_REGISTERED.basin" not in project_text

    def test_clone_uses_initialized_global_project_when_no_object_supplied(self, tmp_project, monkeypatch):
        prj_module = importlib.import_module("hms_commander.HmsPrj")
        global_project = HmsPrj().initialize(tmp_project)
        monkeypatch.setattr(prj_module, "hms", global_project)

        clone_path = HmsBasin.clone_basin(
            "A100_1PCT",
            "A100_GLOBAL_REGISTERED",
        )

        assert isinstance(clone_path, Path)
        assert clone_path.exists()
        assert "A100_GLOBAL_REGISTERED" in global_project.basin_df["name"].tolist()
        project_text = (tmp_project / "A1000000.hms").read_text(encoding="utf-8")
        assert "Basin: A100_GLOBAL_REGISTERED" in project_text
        assert "Filename: A100_GLOBAL_REGISTERED.basin" in project_text


# ---------------------------------------------------------------------------
# Cross-version comparison
# ---------------------------------------------------------------------------

class TestCrossVersion:
    def test_same_subbasin_count(self, basin_path_33, basin_path_411):
        df_33 = HmsBasin.get_subbasins(basin_path_33)
        df_411 = HmsBasin.get_subbasins(basin_path_411)
        assert len(df_33) == len(df_411)

    def test_same_reach_count(self, basin_path_33, basin_path_411):
        df_33 = HmsBasin.get_reaches(basin_path_33)
        df_411 = HmsBasin.get_reaches(basin_path_411)
        assert len(df_33) == len(df_411)

    def test_same_areas(self, basin_path_33, basin_path_411):
        df_33 = HmsBasin.get_subbasins(basin_path_33)
        df_411 = HmsBasin.get_subbasins(basin_path_411)
        # Merge on name and compare areas
        merged = df_33.merge(df_411, on="name", suffixes=("_33", "_411"))
        for _, row in merged.iterrows():
            assert abs(row["area_33"] - row["area_411"]) < 0.01, (
                f"Area mismatch for {row['name']}: {row['area_33']} vs {row['area_411']}"
            )


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------

class TestErrorHandling:
    def test_missing_file(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            HmsBasin.get_subbasins(tmp_path / "nonexistent.basin")

    def test_missing_subbasin(self, basin_path_33):
        with pytest.raises(ValueError):
            HmsBasin.get_loss_parameters(basin_path_33, "DOES_NOT_EXIST")
