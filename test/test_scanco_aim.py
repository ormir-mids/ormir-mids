"""Offline tests of the Scanco AIM/ISQ path: header mapping, generation folders and derived images."""
import json

import numpy as np
import pytest
import SimpleITK as sitk

import ormir_mids.scanco2omids as scanco2omids
from ormir_mids.converters.ct import ScancoConverter
from ormir_mids.utils.headers import scanco_volume_to_mids

# Metadata as ormir_xct's file_reader passes it on (strings), from a real XtremeCT II AIM
ORIGINAL_META = {
    "Energy": "68.0", "Intensity": "1.47", "SampleTime": "43.0", "NumberOfProjections": "900",
    "MuScaling": "8192.0", "MuWater": "0.2422", "RescaleSlope": "1593.59302",
    "RescaleIntercept": "-390.541992", "ReconstructionAlg": "3",
    "MeasurementIndex": "1636", "PatientName": "158546",
}
DERIVED_META = {
    "Energy": "0.0", "Intensity": "0.0", "SampleTime": "0.0", "NumberOfProjections": "0",
    "MuScaling": "1.0", "MuWater": "0.7032999992370605", "RescaleSlope": "1.0",
    "RescaleIntercept": "0.0", "ReconstructionAlg": "0",
    "MeasurementIndex": "1636", "PatientName": "158546",
}


def _make_volume(file_name, voxel_size_mm, meta, values):
    array = np.random.default_rng(0).choice(values, size=(4, 5, 6)).astype(np.int16)
    image = sitk.GetImageFromArray(array)
    image.SetSpacing((voxel_size_mm,) * 3)
    for key, value in meta.items():
        image.SetMetaData(key, value)
    return scanco_volume_to_mids(image, f"/data/00001636/{file_name}"), array


def _writers(med_volume):
    """The Scanco converters that would write this volume."""
    assert ScancoConverter.is_dataset_compatible(med_volume)
    return [c for c in ScancoConverter.get_children() if c.is_dataset_compatible(med_volume)]


@pytest.mark.parametrize("voxel_size, folder", [
    (0.082, "xcti"), (0.164, "xcti"),
    (0.0607, "xctii"), (0.1215, "xctii"),  # 0.1215: 2x downsampled export, like the QC1 phantom DICOM
    (0.246, "xcti"), (0.2428, "xctii"),  # 3 x 82 and 4 x 60.7 um, distinct at 0.5%
    (0.1, "hrpqct"), (0.07, "hrpqct"),
])
def test_original_folder_from_voxel_size(voxel_size, folder):
    med_volume, _ = _make_volume("C0001592_UNCOMP.AIM", voxel_size, ORIGINAL_META, [-100, 2000])
    (writer,) = _writers(med_volume)
    assert writer.get_directory() == folder
    assert writer.get_file_name("anon") == f"sub-anon_{folder}"
    header = writer.convert_dataset(med_volume).omids_header
    assert header["ImageType"] == "ORIGINAL"
    assert header["XRayEnergy"] == 68.0
    assert header["RescaleSlope"] == pytest.approx(1593.59302 / 8192)


@pytest.mark.parametrize("token, desc", [("CORT_MASK", "cortmask"), ("TRAB_MASK", "trabmask"), ("SEG", "seg")])
def test_derived_named_from_aim_name(token, desc):
    med_volume, array = _make_volume(f"C0001592_{token}_UNCOMP.AIM", 0.0607, DERIVED_META, [0, 126, 127])
    (writer,) = _writers(med_volume)
    assert writer.get_file_name("anon") == f"sub-anon_desc-{desc}_xctii"
    converted = writer.convert_dataset(med_volume)
    assert converted.omids_header["ImageType"] == "DERIVED"
    assert "XRayEnergy" not in converted.omids_header
    np.testing.assert_array_equal(np.sort(converted.volume, axis=None), np.sort(array, axis=None))


def test_unknown_derived_aim_is_not_converted():
    med_volume, _ = _make_volume("C0001592_GOBJ_UNCOMP.AIM", 0.0607, DERIVED_META, [0, 127])
    assert _writers(med_volume) == []


def test_all_images_in_one_folder(tmp_path, monkeypatch):
    volumes = [
        _make_volume(f"C0001592_{name}.AIM", 0.0607, meta, values)[0]
        for name, meta, values in [
            ("CORT_MASK_UNCOMP", DERIVED_META, [0, 127]),
            ("SEG_UNCOMP", DERIVED_META, [0, 126, 127]),
            ("TRAB_MASK_UNCOMP", DERIVED_META, [0, 127]),
            ("UNCOMP", ORIGINAL_META, [-100, 2000]),
        ]
    ]
    monkeypatch.setattr(scanco2omids, "load_scanco", lambda path: volumes)
    scanco2omids.convert_scanco_to_ormirmids(tmp_path / "in", tmp_path / "out", "anon", False, None, False, True, True)

    folder = tmp_path / "out" / "sub-anon" / "xctii"
    expected = {
        "sub-anon_xctii": "ORIGINAL",
        "sub-anon_desc-cortmask_xctii": "DERIVED",
        "sub-anon_desc-trabmask_xctii": "DERIVED",
        "sub-anon_desc-seg_xctii": "DERIVED",
    }
    assert sorted(p.name for p in folder.glob("*.nii.gz")) == sorted(f"{n}.nii.gz" for n in expected)
    for name, image_type in expected.items():
        assert json.loads((folder / f"{name}.json").read_text())["ImageType"] == image_type
