"""
Scanco AIM/ISQ files read with aimio-py as ORMIR-MIDS medical volumes.

The header mirrors what the DICOM reader stores for Scanco's own DICOM export: DICOM tags (Scanco's private
ones included), split by separate_headers, so the CT converters, save_omids and save_dicom treat both paths
alike. Voxel values are never changed: HU and BMD come from the rescale tags. The complete file header, which
DICOM tags cannot hold, is kept as a dict in the main JSON ("ScancoHeader").
"""
import re
from pathlib import Path

import numpy as np
from py_aimio import image_info

from ..converters.ct import ScancoConverter
from .headers import separate_headers
from .io import read_scanco_file
from .OMidsMedVolume import OMidsMedVolume as MedicalVolume

_MICRON_TO_MM = 1e-3

_CT_IMAGE_STORAGE = '1.2.840.10008.5.1.4.1.1.2'
_EXPLICIT_VR_LITTLE_ENDIAN = '1.2.840.10008.1.2.1'

# Key of each field in the AIM processing log and in the flat ISQ header (None: not in that format)
_SCANCO_FIELDS = {
    'patient_name': ('Patient Name', 'name'),
    'patient_index': ('Index Patient', 'patient_index'),
    'measurement_index': ('Index Measurement', 'index_measurement'),
    'scanner_id': ('Scanner ID', 'scanner_id'),
    'scanner_type': ('Scanner type', 'scanner_type'),
    'energy_v': ('Energy [V]', 'energy'),
    'intensity_ua': ('Intensity [uA]', 'intensity'),
    'integration_us': ('Integration time [us]', 'sampletime_us'),
    'projections': ('No. projections per 180', 'nr_of_projections'),
    'recon_alg': ('Reconstruction-Alg.', 'recon_alg'),
    'scan_distance_um': ('Scan Distance [um]', 'scandist_um'),
    'original_file': ('Original file', None),
    'mu_scaling': ('Mu_Scaling', 'mu_scaling'),
    'mu_water': ('HU: mu water', 'mu_water'),
    'density_slope': ('Density: slope', 'density_slope'),  # per 1/cm, like (0029,1004) in Scanco DICOM
    'density_intercept': ('Density: intercept', 'rescale_intercept'),
    'calibration_data': ('Calibration Data', None),
    'calibration_unit_type': ('Calib. default unit type', None),
    'density_unit': ('Density: unit', 'rescale_units'),
    'parameter_name': ('Parameter name', None),
    'parameter_units': ('Parameter units', None),
    'scaling_factor': ('Scaled by factor', None),
    'min_data_value': ('Minimum data value', 'min_data_value'),
    'max_data_value': ('Maximum data value', 'max_data_value'),
    'mean_data_value': ('Average data value', None),
    'sd_data_value': ('Standard data deviation', None),
}

# Patient values: kept in the patient header only and blanked elsewhere, as separate_headers does for DICOM
_PATIENT_LOG_KEYS = ('Patient Name', 'Index Patient')
_PATIENT_ISQ_KEYS = ('name', 'patient_index')

_LOG_BOOLEANS = {'True': True, 'False': False}

# Tags copied from a single field: field, tag, VR, conversion to DICOM units
_ACQUISITION_TAGS = (
    ('energy_v', '00180060', 'DS', lambda v: float(v) / 1000),  # KVP: V -> kV
    ('scan_distance_um', '00180090', 'DS', lambda v: float(v) / 1000),  # DataCollectionDiameter: um -> mm
    ('integration_us', '00181150', 'IS', lambda v: round(float(v) / 1000)),  # ExposureTime: us -> ms
    ('recon_alg', '00181210', 'SH', str),  # ConvolutionKernel
)
_CALIBRATION_TAGS = (
    ('mu_scaling', '00291000', 'IS', lambda v: round(float(v))),
    ('calibration_data', '00291001', 'LO', str),
    ('calibration_unit_type', '00291002', 'LO', str),
    ('density_unit', '00291003', 'LO', str),
    ('density_slope', '00291004', 'DS', float),
    ('density_intercept', '00291005', 'DS', float),
    ('mu_water', '00291006', 'DS', float),  # 1/cm
)
_STATISTICS_TAGS = (
    ('parameter_name', '00291100', 'LO', str),
    ('parameter_units', '00291101', 'LO', str),
    ('scaling_factor', '00291102', 'DS', float),
    ('min_data_value', '00291103', 'DS', float),
    ('max_data_value', '00291104', 'DS', float),
    ('mean_data_value', '00291105', 'DS', float),
    ('sd_data_value', '00291106', 'DS', float),
)


def jsonable(value):
    """ Coerces aimio-py metadata (numpy values, tuples, nested dicts) into something json.dump can handle

    Parameters:
        value (Any): the value to coerce

    Returns:
        Any: a value made only of dict/list/str/int/float/bool/None
    """
    if isinstance(value, np.ndarray):
        value = value.tolist()
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, (int, float, str, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    return str(value)


def _is_aim_meta(meta):
    """ Distinguishes AIM metadata (nested under processing_log) from flat ISQ metadata """
    return "processing_log" in meta


def _scanco_affine(meta):
    """ Builds the RAS+ affine pyvoxel expects from the geometry aimio-py computes (LPS+, as ITK)

    aimio-py's AIM reader reports spacing/origin in millimeters, but its ISQ reader reports
    them in micrometers (verified against real files: ISQ spacing equals dimensions_um /
    dimensions, unconverted). Both are normalized to millimeters here.

    Parameters:
        meta (dict): Scanco metadata, as returned by read_scanco_file

    Returns:
        np.ndarray: a 4x4 RAS+ affine matrix, in millimeters, for an array with axes (y, x, z)
    """
    spacing = np.asarray(meta["spacing"], dtype=float)
    origin = np.asarray(meta["origin"], dtype=float)
    if not _is_aim_meta(meta):
        spacing = spacing * _MICRON_TO_MM
        origin = origin * _MICRON_TO_MM
    direction = np.asarray(meta["direction"], dtype=float).reshape(3, 3)
    affine = np.eye(4)
    affine[:3, :3] = direction @ np.diag(spacing)
    affine[:3, 3] = origin
    affine[:2] = -affine[:2]  # LPS+ -> RAS+, as voxel's MedicalVolume.from_sitk
    # array axes (y, x, z): rows, columns and slices, as voxel's DicomReader returns Scanco's DICOM export
    return affine[:, [1, 0, 2, 3]]


def _scanco_fields(meta):
    """ The fields of _SCANCO_FIELDS found in the AIM processing log or in the ISQ header """
    is_aim = _is_aim_meta(meta)
    source = meta.get("processing_log") if is_aim else meta
    if not isinstance(source, dict):  # aimio-py leaves a log it cannot parse as text
        source = {}
    fields = {}
    for name, (aim_key, isq_key) in _SCANCO_FIELDS.items():
        key = aim_key if is_aim else isq_key
        value = source.get(key) if key else None
        if isinstance(value, list):  # aimio-py parses a bracketed log value, e.g. "[1/cm]", into a list
            value = '[' + ' '.join(str(v) for v in value) + ']'
        if isinstance(value, str):
            value = value.strip()
        if value is not None and value != '':
            fields[name] = value
    return fields


def _file_name(path):
    """ The file name of a path from the Scanco system, without its folders, which can contain the patient index
    (e.g. "dk0:[microct.data.00000183.00001636]c0001592.isq" -> "c0001592.isq") """
    return re.split(r'[\]/\\]', str(path).strip())[-1]


def _ds(value):
    """ A float short enough for a DICOM decimal string (16 characters) """
    return float(f'{float(value):.10g}')


def _element(vr, *values):
    """ A DICOM JSON element """
    return {'vr': vr, 'Value': list(values)}


def _copy_tags(fields, table):
    """ The tags of a table (field, tag, VR, conversion) whose field is present """
    tags = {}
    for name, tag, vr, convert in table:
        if name in fields:
            value = convert(fields[name])
            tags[tag] = _element(vr, _ds(value) if vr == 'DS' else value)
    return tags


def _scanco_dicom_header(fields, path):
    """ The DICOM tags of a Scanco image, as Scanco's DICOM export writes them

    Parameters:
        fields (dict): the fields of the file, from _scanco_fields
        path (str or pathlib.Path): the Scanco file

    Returns:
        dict: the header as a DICOM JSON dictionary
    """
    # Masks and segmentations record no acquisition: energy and projections are both 0 (or missing)
    is_derived = float(fields.get('energy_v', 0)) == 0 and float(fields.get('projections', 0)) == 0
    measurement_index = int(fields.get('measurement_index', 0))
    header = {
        '00080008': _element('CS', *(['DERIVED', 'SECONDARY', 'AXIAL'] if is_derived
                                     else ['ORIGINAL', 'PRIMARY', 'AXIAL'])),  # ImageType
        '00080016': _element('UI', _CT_IMAGE_STORAGE),  # SOPClassUID
        '00080060': _element('CS', 'CT'),  # Modality
        '00080070': _element('LO', 'SCANCO Medical'),  # Manufacturer
        '0008103E': _element('LO', Path(path).stem),  # SeriesDescription: the file name, read by the converters
        '00100010': _element('PN', {'Alphabetic': str(fields.get('patient_name', ''))}),  # PatientName
        '00100020': _element('LO', str(fields.get('patient_index', ''))),  # PatientID
        '00200011': _element('IS', measurement_index),  # SeriesNumber, used by scanco2omids
        '00200012': _element('IS', measurement_index),  # AcquisitionNumber, as in Scanco DICOM
        '00290010': _element('LO', 'SCANCO calibration'),  # private creator of (0029,10xx)
    }
    if 'scanner_type' in fields:  # masks have no scanner type
        header['00081090'] = _element('LO', str(fields['scanner_type']))  # ManufacturerModelName
    if 'scanner_id' in fields:
        header['00181000'] = _element('LO', str(fields['scanner_id']))  # DeviceSerialNumber
    if 'original_file' in fields:
        header['00190010'] = _element('LO', 'SCANCO scan parameters')  # private creator of (0019,10xx)
        header['00191005'] = _element('ST', _file_name(fields['original_file']))

    if is_derived:
        # Labels have no calibration: identity functions, so HU and BMD equal the stored labels
        header.update({
            '00281052': _element('DS', 0.0),  # RescaleIntercept
            '00281053': _element('DS', 1.0),  # RescaleSlope
            '00291000': _element('IS', 1),  # Scanco MuScaling
            '00291004': _element('DS', 1.0),  # Scanco density slope
            '00291005': _element('DS', 0.0),  # Scanco density intercept
        })
    else:
        header.update(_copy_tags(fields, _ACQUISITION_TAGS))
        header.update(_copy_tags(fields, _CALIBRATION_TAGS))
        if 'integration_us' in fields and 'intensity_ua' in fields:
            # ExposureInuAs: uA x s
            exposure = float(fields['intensity_ua']) * float(fields['integration_us']) / 1e6
            header['00181153'] = _element('IS', round(exposure))
        mu_scaling, mu_water = float(fields.get('mu_scaling', 0)), float(fields.get('mu_water', 0))
        if mu_scaling > 0 and mu_water > 0:
            # HU, as in Scanco DICOM: stored value / (MuScaling x MuWater) x 1000 - 1000
            header['00281052'] = _element('DS', -1000.0)  # RescaleIntercept
            header['00281053'] = _element('DS', _ds(1000 / (mu_scaling * mu_water)))  # RescaleSlope

    statistics = _copy_tags(fields, _STATISTICS_TAGS)
    if statistics:
        header['00290011'] = _element('LO', 'SCANCO statistics')  # private creator of (0029,11xx)
        header.update(statistics)
    return header


def _geometry_tags(affine, shape, dtype):
    """ Geometry and pixel tags as the DICOM reader stores them, computed from the RAS+ affine so that
    save_dicom (pyvoxel's DicomWriter, which reads the geometry from the tags) rebuilds the same affine

    Parameters:
        affine (np.ndarray): the RAS+ affine of the volume
        shape (tuple): the shape of the volume (rows, columns, slices)
        dtype (np.dtype): the data type of the volume

    Returns:
        dict: the tags as a DICOM JSON dictionary
    """
    lps = affine.copy()
    lps[:2] = -lps[:2]  # RAS+ -> LPS+ (DICOM)
    axis0, axis1, slice_vector = lps[:3, 0], lps[:3, 1], lps[:3, 2]
    # Row direction: along array axis 1; column direction: along axis 0 (pyvoxel's to_RAS_affine)
    orientation = np.concatenate([axis1 / np.linalg.norm(axis1), axis0 / np.linalg.norm(axis0)])
    slice_direction = slice_vector / np.linalg.norm(slice_vector)
    positions = [lps[:3, 3] + k * slice_vector for k in range(shape[2])]
    bits = np.dtype(dtype).itemsize * 8
    return {
        '00180050': _element('DS', _ds(np.linalg.norm(slice_vector))),  # SliceThickness
        # InstanceNumber, from 0 as in Scanco DICOM: load_dicom sorts the slices by it
        '00200013': {'vr': 'IS', 'Value': [[k] for k in range(shape[2])], 'isList': True},
        '00200032': {'vr': 'DS', 'Value': [[_ds(x) for x in p] for p in positions], 'isList': True},  # ImagePositionPatient
        '00200037': _element('DS', *(_ds(x) for x in orientation)),  # ImageOrientationPatient
        '00201041': {'vr': 'DS', 'Value': [[_ds(p @ slice_direction)] for p in positions], 'isList': True},  # SliceLocation
        '00280002': _element('US', 1),  # SamplesPerPixel
        '00280004': _element('CS', 'MONOCHROME2'),  # PhotometricInterpretation
        '00280010': _element('US', int(shape[0])),  # Rows
        '00280011': _element('US', int(shape[1])),  # Columns
        # PixelSpacing, in the order pyvoxel's to_RAS_affine pairs it with the orientation
        '00280030': _element('DS', _ds(np.linalg.norm(axis1)), _ds(np.linalg.norm(axis0))),
        '00280100': _element('US', bits),  # BitsAllocated
        '00280101': _element('US', bits),  # BitsStored
        '00280102': _element('US', bits - 1),  # HighBit
        '00280103': _element('US', int(np.issubdtype(dtype, np.signedinteger))),  # PixelRepresentation
    }


def _raw_log_line(line):
    """ A processing log line without its patient value, and with the original file name only """
    for key in _PATIENT_LOG_KEYS:
        if line.startswith(key):
            return key
    original_file = re.match(r'(Original file\s+)(.+)$', line)
    if original_file:
        return original_file.group(1) + _file_name(original_file.group(2))
    return line


def _log_entry(key, value):
    """ A parsed processing log entry: patient values blanked, the original file name only, booleans as
    booleans and the key without a trailing colon (e.g. "Procedure:") """
    if key in _PATIENT_LOG_KEYS:
        value = ''
    elif key == 'Original file':
        value = _file_name(value)
    elif isinstance(value, str):
        value = _LOG_BOOLEANS.get(value.strip(), value)
    return key.rstrip(':'), value


def _scanco_header(meta, path):
    """ The complete aimio-py header, which DICOM tags cannot hold: JSON-safe, with file names instead of
    paths, and with the patient values blanked (they are in the patient header)

    Parameters:
        meta (dict): Scanco metadata, as returned by read_scanco_file
        path (str or pathlib.Path): the Scanco file

    Returns:
        dict: the header
    """
    source = dict(meta)
    if 'filename' in source:
        source['filename'] = Path(str(source['filename'])).name
    if _is_aim_meta(meta):
        log = meta.get('processing_log')
        if isinstance(log, dict):
            source['processing_log'] = dict(_log_entry(k, v) for k, v in log.items())
        # aimio-py rebuilds processing_log_raw from the parsed log, which keeps one value per key
        # (e.g. only the last "Minimum data value"): the original text is kept instead, line by line
        raw_log = image_info(str(path)).get('processing_log', '')
        source['processing_log_raw'] = [_raw_log_line(line.rstrip()) for line in str(raw_log).splitlines()]
    else:
        for key in _PATIENT_ISQ_KEYS:
            if key in source:
                source[key] = ''
    return jsonable(source)


def read_scanco(path):
    """
    Reads a Scanco AIM or ISQ file into an ORMIR-MIDS medical volume, with the voxel values as stored in the file.
    The array axes are (y, x, z): rows, columns and slices, as for Scanco's DICOM export read with load_dicom.

    Parameters:
        path (str or pathlib.Path): Path to the Scanco file. VMS version suffixes (e.g. "scan.AIM;3") are supported.

    Returns:
        OMidsMedVolume: the volume, with omids_header (including the complete file header as "ScancoHeader"),
            patient_header, extra_header and meta_header populated.
    """
    image, meta = read_scanco_file(path)
    med_volume = MedicalVolume(np.transpose(image, (1, 2, 0)), _scanco_affine(meta))  # (z,y,x) -> (y,x,z)
    med_volume.path = str(path)

    raw_header = _scanco_dicom_header(_scanco_fields(meta), path)
    raw_header.update(_geometry_tags(med_volume.affine, med_volume.volume.shape, med_volume.volume.dtype))
    omids_header, patient_header, extra_header = separate_headers(raw_header)
    omids_header['ScancoHeader'] = _scanco_header(meta, path)
    med_volume.omids_header = omids_header
    med_volume.bids_header = omids_header  # for compatibility
    med_volume.patient_header = patient_header
    med_volume.extra_header = extra_header
    med_volume.meta_header = {
        '00020002': _element('UI', _CT_IMAGE_STORAGE),  # MediaStorageSOPClassUID
        '00020010': _element('UI', _EXPLICIT_VR_LITTLE_ENDIAN),  # TransferSyntaxUID
    }
    return med_volume


def convert_volume(med_volume):
    """
    Converts a volume read by read_scanco with the Scanco converters compatible with it. Nothing is written.

    Parameters:
        med_volume (MedicalVolume): the volume to convert

    Yields:
        tuple: (converter class, converted volume) for each compatible converter
    """
    if not ScancoConverter.is_dataset_compatible(med_volume):
        return
    for converter_class in ScancoConverter.get_children():
        if converter_class.is_dataset_compatible(med_volume):
            yield converter_class, converter_class.convert_dataset(med_volume)
