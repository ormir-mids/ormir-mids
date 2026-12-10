import json
import os
from collections import namedtuple
from pathlib import Path

from py_aimio import read_image as read_scanco_image
from voxel import DicomReader, DicomWriter, NiftiReader, NiftiWriter

from ..utils import headers

# Scanco files listed by scanco_files: image volumes only
SCANCO_EXTENSIONS = (".aim", ".isq")


# Convenience tuple to hold an image (numpy.ndarray) and metadata (dict).
numpy_image_tuple = namedtuple("NumpyImageTuple", ["image", "metadata"])
# file extensions compatible with aimio-py
scanco_file_extensions = [".isq", ".aim", ".scv", ".gobj"]


class UnsupportedScancoExtensionError(ValueError):
    """Custom error raised when a Scanco file has an extension not handled by `read_scanco_file`."""

def load_dicom(path, group_by = None):
    """
    Loads all dicom files in a folder.

    Parameters:
        path (str): Path to the folder
        group_by (str): If not None, group the volumes by the specified header

    Returns:
        MedicalVolume with muscle-bids headers
    """
    dicom_reader = DicomReader(num_workers=0, group_by=['SeriesInstanceUID', 'ImageOrientationPatient'], sort_by='InstanceNumber', ignore_ext=True)
    volume_list = dicom_reader.load(path)
    out = []
    for medical_volume in volume_list:
        setattr(medical_volume, 'path', path)
        new_volume = headers.dicom_volume_to_mids(medical_volume)
        if group_by is not None:
            new_volume = headers.group(new_volume, group_by)
        out.append(new_volume)
    return out


def scanco_files(path):
    """
    Lists the Scanco AIM and ISQ files in a folder (not in its subfolders).

    Parameters:
        path (str or pathlib.Path): Path to the folder

    Returns:
        list: pathlib.Path of each file, sorted by file name
    """
    # VMS version suffixes (e.g. "scan.AIM;3") are read in place
    return sorted(
        f for f in Path(path).iterdir()
        if f.is_file() and f.suffix.lower().split(";", 1)[0] in SCANCO_EXTENSIONS
    )


def load_scanco(path, group_by=None):
    """
    Loads all Scanco AIM and ISQ files in a folder (not in its subfolders).

    Parameters:
        path (str or pathlib.Path): Path to the folder
        group_by (str): If not None, group the volumes by the specified header

    Returns:
        list: MedicalVolumes with ORMIR-MIDS headers, sorted by file name
    """
    from .scanco import read_scanco  # imported here: scanco imports this module

    out = []
    for scanco_file in scanco_files(path):
        new_volume = read_scanco(scanco_file)
        if group_by is not None:
            new_volume = headers.group(new_volume, group_by)
        out.append(new_volume)
    return out


def load_dicom_with_subfolders(path):
    """
    Loads all dicom files in a folder and its subfolders.

    Parameters:
        path (str): Path to the root folder

    Returns:
        list: List of dicom volumes

    """
    dicom_reader = DicomReader(num_workers=0, group_by='SeriesInstanceUID', ignore_ext=True)
    def _read_dicom_recursive(rootdir):
        try:
            output_list = dicom_reader.load(rootdir)
        except (FileNotFoundError, KeyError, ValueError) as e:
            print(f"Warning: Could not load DICOM from {rootdir}: {type(e).__name__}: {e}")
            output_list = []
        for element in output_list:
            setattr(element, 'path', rootdir)
        for file in os.listdir(rootdir):
            d = os.path.join(rootdir, file)
            if os.path.isdir(d):
                print(d)
                output_list.extend(_read_dicom_recursive(d))
        return output_list

    med_volumes = _read_dicom_recursive(path)
    out = []
    for volume in med_volumes:
        try:
            new_volume = headers.dicom_volume_to_mids(volume)
        except:
            print("Warning: could not convert volume")
            continue
        out.append(new_volume)
    return out


def save_dicom(path, medical_volume, new_series = True):
    """
    Saves a volume to a folder.

    Parameters:
        path (str): Path to the folder
        medical_volume (MedicalVolume): The volume to save
        new_series (bool): If True, a new series is created

    Returns:
        None
    """
    new_volume = headers.mids_volume_to_dicom(medical_volume, new_series)
    #print(new_volume.headers().shape)
    dicom_writer = DicomWriter(num_workers=0)
    dicom_writer.save(new_volume, path)


def load_omids(nii_file):
    """
    Loads a nifti file and its corresponding json files.

    Parameters:
        nii_file (str): Path to the nifti file

    Returns:
        MedicalVolume: The loaded volume
    """
    nifti_reader = NiftiReader()
    medical_volume = nifti_reader.load(nii_file)
    json_base_name = nii_file

    # remove extensions
    if json_base_name.lower().endswith('.gz'):
        json_base_name = json_base_name[:-3]
    if json_base_name.lower().endswith('.nii'):
        json_base_name = json_base_name[:-4]

    try:
        with open(json_base_name + '.json', 'r') as f:
            omids_header = json.load(f)
    except FileNotFoundError:
        omids_header = {}

    try:
        with open(json_base_name + '_patient.json', 'r') as f:
            patient_header = json.load(f)
    except FileNotFoundError:
        patient_header = {}

    try:
        with open(json_base_name + '_extra.json', 'r') as f:
            extra_and_meta_header = json.load(f)
    except FileNotFoundError:
        extra_and_meta_header = {'extra': {}, 'meta': {}}

    setattr(medical_volume, 'meta_header', extra_and_meta_header['meta'])
    setattr(medical_volume, 'omids_header', omids_header)
    setattr(medical_volume, 'bids_header', omids_header) # for compatibility
    setattr(medical_volume, 'patient_header', patient_header)
    setattr(medical_volume, 'extra_header', extra_and_meta_header['extra'])

    return medical_volume


def save_omids(nii_file, medical_volume, save_patient_json=True, save_extra_json=True):
    """
    Saves a volume to a nifti file and its corresponding json files.

    Parameters:
        nii_file (str): Path to the nifti file
        medical_volume (MedicalVolume): The volume to save

    Returns:
        None
    """
    nifti_writer = NiftiWriter()
    nifti_writer.save(medical_volume, nii_file)
    json_base_name = nii_file

    # remove extensions
    if json_base_name.lower().endswith('.gz'):
        json_base_name = json_base_name[:-3]
    if json_base_name.lower().endswith('.nii'):
        json_base_name = json_base_name[:-4]

    extra_and_meta_header = {}

    extra_and_meta_header['meta'] = getattr(medical_volume, 'meta_header', {})
    extra_and_meta_header['extra'] = getattr(medical_volume, 'extra_header', {})
    omids_header = getattr(medical_volume, 'omids_header', {})
    patient_header = getattr(medical_volume, 'patient_header', {})

    with open(json_base_name + '.json', 'w') as f:
        json.dump(omids_header, f, indent=2)

    if save_patient_json:
        with open(json_base_name + '_patient.json', 'w') as f:
            json.dump(patient_header, f, indent=2)

    if save_extra_json:
        with open(json_base_name + '_extra.json', 'w') as f:
            json.dump(extra_and_meta_header, f, indent=2)

save_bids = save_omids

def find_omids(path, suffix):
    """
    Finds an ORMIR-MIDS dataset with a specific suffix (e.g. mese).

    Parameters:
        path (str): Path to the root folder
        suffix (str): Suffix of the bids dataset

    Returns:
        list: List of paths to the bids datasets
    """

    file_pattern = (suffix + '.nii.gz').lower()

    found_files = []

    for root, dirs, files in os.walk(path):
        for f in files:
            if f.lower().endswith(file_pattern):
                found_files.append(os.path.join(root, f))

    return found_files

def read_scanco_file(path, **kwargs):
    """
    Read a HR-pQCT (Scanco) AIM, ISQ, SCV, GOBJ image using the py_aimio library.

    Parameters:
        path (str or pathlib.Path): Path to the Scanco file to read. Strings
            or path-like objects are accepted. VMS-style paths with a trailing
            version suffix such as "scan.AIM;3" are supported.
        **kwargs: Additional keyword arguments passed to read_scanco_image.

    Returns:
        NumpyImageTuple (tuple): A tuple-like object containing the loaded image array and its
            associated metadata as (numpy.ndarray, dict).
    """
    # check if the input file path is a `Path` object, if not convert it to a `Path` object
    if not isinstance(path, Path):
        path = Path(path)

    if not path.exists():
        raise FileNotFoundError(f"Input file {path} does not exist.")

    # Get the file extension and check if it's readable. VMS-style paths may carry
    # a trailing version number (e.g. "scan.AIM;3"), so strip that off before matching.
    # The file itself is opened using the original, unmodified path.
    input_extension = path.suffix.lower().split(";", 1)[0]

    if input_extension in scanco_file_extensions:
        image, metadata = read_scanco_image(path, **kwargs)
    else:
        raise UnsupportedScancoExtensionError(
            f"Input file {path} has an unsupported file extension. Supported extensions are: {scanco_file_extensions}"
        )

    return numpy_image_tuple(image, metadata)
