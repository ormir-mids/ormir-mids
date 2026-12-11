"""Offline tests of the Scanco AIM/ISQ path: header mapping, generation folders and derived images."""
import json
from unittest import mock

import numpy as np
import pytest
from py_aimio import dict_to_log

import ormir_mids
import ormir_mids.scanco2omids as scanco2omids
from ormir_mids.utils.scanco import convert_volume

# Processing logs as aimio-py parses them, from the AIMs of one real XtremeCT II measurement
ORIGINAL_LOG = {
    "Patient Name": 158546, "Index Patient": 183, "Index Measurement": 1636, "Site": 38,
    "Scanner ID": 3413, "Scanner type": 9, "Position Slice 1 [um]": 152599, "No. samples": 2304,
    "No. projections per 180": 900, "Scan Distance [um]": 139852, "Integration time [us]": 43000,
    "Reconstruction-Alg.": 3, "Energy [V]": 68000, "Intensity [uA]": 1470, "Mu_Scaling": 8192,
    "Calibration Data": "68kVp, BH: 200 mg HA/ccm, Scaling 8192", "Calib. default unit type": "2 (Density)",
    "Density: unit": "mg HA/ccm", "Density: slope": 1593.59302, "Density: intercept": -390.541992,
    "HU: mu water": 0.2422,
}
DERIVED_LOG = {
    "Patient Name": 158546, "Index Patient": 183, "Index Measurement": 1636, "Mu_Scaling": 1, "Scanner ID": 3413,
}


def _make_volume(file_name, voxel_size_mm, log, values):
    array = np.random.default_rng(0).choice(values, size=(4, 5, 6)).astype(np.int16)  # (z, y, x)
    meta = {
        "processing_log": dict(log),
        "spacing": (voxel_size_mm,) * 3,
        "origin": (0.0, 0.0, 0.0),
        "direction": (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0),
    }
    with mock.patch("ormir_mids.utils.scanco.read_scanco_file", return_value=(array, meta)), \
            mock.patch("ormir_mids.utils.scanco.image_info", return_value={"processing_log": dict_to_log(log)}):
        return ormir_mids.read_scanco(f"/data/00001636/{file_name}"), array


@pytest.mark.parametrize("scanner_id, folder", [
    (3399, "xcti"), (3400, "xctii"), (3413, "xctii"),  # the voxel size (60.7 um) plays no part
    (None, "hrpqct"),  # no Scanner ID in the file
])
def test_original_folder_from_scanner_id(scanner_id, folder):
    log = {k: v for k, v in {**ORIGINAL_LOG, "Scanner ID": scanner_id}.items() if v is not None}
    med_volume, _ = _make_volume("C0001592_UNCOMP.AIM", 0.0607, log, [-100, 2000])
    ((writer, converted),) = convert_volume(med_volume)
    assert writer.get_directory() == folder
    assert writer.get_file_name("anon") == f"sub-anon_{folder}"
    header = converted.omids_header
    assert header["ImageType"] == "ORIGINAL"
    assert header["ManufacturersModelName"] == {"xcti": "XtremeCTI", "xctii": "XtremeCTII", "hrpqct": "HR-pQCT"}[folder]
    assert header.get("DeviceSerialNumber") == (None if scanner_id is None else str(scanner_id))
    # DICOM keywords and units: kV, ms, uAs (1470 uA x 43 ms)
    assert (header["KVP"], header["ExposureTime"], header["ExposureInuAs"]) == (68.0, 43, 63)
    assert not {"XRayEnergy", "XRayExposureTime", "XRayExposure"} & set(header)
    # HU as in Scanco DICOM; BMD through the Scanco density fields
    assert header["RescaleSlope"] == pytest.approx(1000 / (8192 * 0.2422))
    assert header["RescaleIntercept"] == -1000.0
    assert header["ScancoDensitySlope"] == pytest.approx(1593.59302)


@pytest.mark.parametrize("token, desc", [("CORT_MASK", "cortmask"), ("TRAB_MASK", "trabmask"), ("SEG", "seg")])
def test_derived_named_from_aim_name(token, desc):
    med_volume, array = _make_volume(f"C0001592_{token}_UNCOMP.AIM", 0.0607, DERIVED_LOG, [0, 126, 127])
    ((writer, converted),) = convert_volume(med_volume)
    assert writer.get_file_name("anon") == f"sub-anon_desc-{desc}_xctii"
    header = converted.omids_header
    assert header["ImageType"] == "DERIVED"
    assert (header["ManufacturersModelName"], header["DeviceSerialNumber"]) == ("XtremeCTII", "3413")
    # no acquisition (fields omitted), identity calibrations: the labels keep their values in HU and BMD
    for name in ("KVP", "ExposureTime", "ExposureInuAs", "ConvolutionKernel", "ScancoMuWater"):
        assert name not in header, name
    assert (header["RescaleSlope"], header["RescaleIntercept"]) == (1.0, 0.0)
    assert (header["ScancoMuScaling"], header["ScancoDensitySlope"], header["ScancoDensityIntercept"]) == (1, 1.0, 0.0)
    np.testing.assert_array_equal(np.sort(converted.volume, axis=None), np.sort(array, axis=None))


def test_unknown_derived_aim_is_not_converted():
    med_volume, _ = _make_volume("C0001592_GOBJ_UNCOMP.AIM", 0.0607, DERIVED_LOG, [0, 127])
    assert list(convert_volume(med_volume)) == []


def test_read_and_convert_without_writing(tmp_path, monkeypatch):
    """read_scanco and convert_volume, as ormir-xct uses them: ORMIR-MIDS volumes, no file written."""
    monkeypatch.chdir(tmp_path)
    med_volume, _ = _make_volume("C0001592_UNCOMP.AIM", 0.0607, ORIGINAL_LOG, [-100, 2000])
    ((_, converted),) = convert_volume(med_volume)
    assert isinstance(med_volume, ormir_mids.MedicalVolume)
    assert isinstance(converted, ormir_mids.MedicalVolume)
    assert list(tmp_path.iterdir()) == []
    assert {"read_scanco", "load_scanco"} <= set(ormir_mids.__all__)


@pytest.mark.parametrize("session, series_number, folder, prefix", [
    (None, False, "sub-anon/xctii", "sub-anon"),
    ("01", True, "sub-anon/ses-01/xctii", "1636_sub-anon_ses-01"),
])
def test_all_images_in_one_folder(tmp_path, monkeypatch, session, series_number, folder, prefix):
    volumes = {
        name: _make_volume(f"C0001592_{name}.AIM", 0.0607, log, values)[0]
        for name, log, values in [
            ("CORT_MASK_UNCOMP", DERIVED_LOG, [0, 127]),
            ("SEG_UNCOMP", DERIVED_LOG, [0, 126, 127]),
            ("TRAB_MASK_UNCOMP", DERIVED_LOG, [0, 127]),
            ("UNCOMP", ORIGINAL_LOG, [-100, 2000]),
        ]
    }
    monkeypatch.setattr(scanco2omids, "scanco_files", lambda path: list(volumes))
    monkeypatch.setattr(scanco2omids, "read_scanco", lambda name: volumes[name])
    scanco2omids.convert_scanco_to_ormirmids(tmp_path / "in", tmp_path / "out", "anon", False, session,
                                             series_number, True, True)

    folder = tmp_path / "out" / folder
    expected = {
        f"{prefix}_xctii": "ORIGINAL",
        f"{prefix}_desc-cortmask_xctii": "DERIVED",
        f"{prefix}_desc-trabmask_xctii": "DERIVED",
        f"{prefix}_desc-seg_xctii": "DERIVED",
    }
    assert sorted(p.name for p in folder.glob("*.nii.gz")) == sorted(f"{n}.nii.gz" for n in expected)
    for name, image_type in expected.items():
        main_json = json.loads((folder / f"{name}.json").read_text())
        assert main_json["ImageType"] == image_type
        assert main_json["ScancoHeader"]["processing_log"]["Patient Name"] == ""  # only in the patient JSON


def test_recursive_not_supported(tmp_path):
    with pytest.raises(NotImplementedError):
        scanco2omids.convert_scanco_to_ormirmids(tmp_path, tmp_path / "out", recursive=True)
