from typing import Optional

from ..converter_base.abstract_converter import Converter, RootConverter
from ..utils.OMidsMedVolume import OMidsMedVolume as MedicalVolume
from ..utils.headers import get_raw_tag_value, get_modality


def _is_ct(med_volume: MedicalVolume):
    """
    Check if the given MedicalVolume is a CT dataset.
    Args:
        med_volume: The MedicalVolume to test.

    Returns:
        bool: True if the MedicalVolume is a CT dataset, False otherwise.
    """
    if 'CT' not in get_modality(med_volume):
        return False
    else:
        return True


def _test_ima_type(med_volume: MedicalVolume, ima_type: str):
    """
    Test if the given MedicalVolume is of the given type.
    Args:
        med_volume (MedicalVolume): The MedicalVolume to test.
        ima_type (str): The type to test, e.g. 'ORIGINAL' or 'DERIVED'

    Returns:
        bool: True if the MedicalVolume is of the given type, False otherwise.
    """
    ima_type_list = get_raw_tag_value(med_volume, '00080008')
    # Flatten the list if it's nested, don't split strings into characters
    if isinstance(ima_type_list[0], list):
        flat_ima_type = [item for sublist in ima_type_list for item in sublist]
    else:
        flat_ima_type = ima_type_list

    if ima_type in flat_ima_type:
        return True
    return False


# Nominal isotropic voxel size (mm) of each HR-pQCT generation. The Scanco header names no scanner
# model, so the voxel size is the only identifier; any other voxel size goes to the generic 'hrpqct'.
_XCT_VOXEL_SIZE_MM = {'xcti': 0.082, 'xctii': 0.0607}
# Relative tolerance: covers real deviations (0.08% for a 121.5 um export) and stays below 0.65%,
# where the windows of 3 x 82 um and 4 x 60.7 um would start to overlap
_XCT_VOXEL_SIZE_TOLERANCE = 0.005
_XCT_MAX_BINNING = 4  # native voxel size and up to 4x larger (e.g. 121.4 um = 2 x 60.7 um)

# Tokens in the AIM file name of the derived images (masks, segmentations) that are converted
_SCANCO_DERIVED_TOKENS = ('CORT_MASK', 'TRAB_MASK', 'SEG')

_NOT_AVAILABLE = 'n/a'  # ORMIR-MIDS marker of a missing value

# Main JSON fields of the HR-pQCT images and the DICOM tag each one comes from, in DICOM units
_XCT_JSON_FIELDS = {
    'KVP': '00180060',
    'ExposureTime': '00181150',
    'XRayEnergy': '00180060',  # kV
    'XRayExposureTime': '00181150',  # ms
    'XRayExposure': '00181153',  # uAs
    'ConvolutionKernel': '00181210',
    # stored values -> HU
    'RescaleIntercept': '00281052',
    'RescaleSlope': '00281053',
    # stored values -> BMD (mg HA/ccm): stored x ScancoDensitySlope / ScancoMuScaling + ScancoDensityIntercept
    'ScancoMuScaling': '00291000',
    'ScancoDensitySlope': '00291004',
    'ScancoDensityIntercept': '00291005',
    'ScancoMuWater': '00291006',
}


def _raw_value_or_na(med_volume: MedicalVolume, tag: str):
    """
    Get the value of a DICOM tag, or 'n/a' if the volume does not have it (e.g. the acquisition of a mask).
    """
    try:
        return get_raw_tag_value(med_volume, tag)[0]
    except (KeyError, IndexError, TypeError):
        return _NOT_AVAILABLE


def _get_xct_generation(med_volume: MedicalVolume):
    """
    Get the HR-pQCT generation of the given MedicalVolume from its voxel size: the native voxel
    size of one generation or an integer multiple of it (e.g. downsampled exports).
    Temporary: a more reliable criterion is still needed.
    Args:
        med_volume (MedicalVolume): The MedicalVolume to test.

    Returns:
        str: 'xcti' (first generation, ~82 um), 'xctii' (second generation, ~61 um),
             or 'hrpqct' if the voxel size matches neither or both.
    """
    matches = set()
    for generation, voxel_size in _XCT_VOXEL_SIZE_MM.items():
        for factor in range(1, _XCT_MAX_BINNING + 1):
            nominal = factor * voxel_size
            if all(abs(s - nominal) <= _XCT_VOXEL_SIZE_TOLERANCE * nominal for s in med_volume.pixel_spacing):
                matches.add(generation)
    return matches.pop() if len(matches) == 1 else 'hrpqct'


def _get_image_indices(med_volume: MedicalVolume):
    """
    Get the indices for magnitude, phase, and reco for the given MedicalVolume.
    Args:
        med_volume (MedicalVolume): The MedicalVolume to test.

    Returns:
        dictionary: A dictionary containing lists of indices for conventional and/or photon-counting CT.
    """
    ima_index = {'ct': [],
                 'pcct': [],
                 'cbct': [],
                 'xcti': [],
                 'xctii': [],
                 'hrpqct': []
                 }

    ima_type_list = get_raw_tag_value(med_volume, '00080008')
    # Flatten if nested
    if isinstance(ima_type_list[0], list):
        flat_ima_type = [item for sublist in ima_type_list for item in sublist]
    else:
        flat_ima_type = ima_type_list

    for i in range(len(flat_ima_type)):
        if flat_ima_type[i] == 6:
            ima_index['pcct'].append(i)
        else:
            _manufacturer = get_raw_tag_value(med_volume, '00080070')[0]
            _series_description = get_raw_tag_value(med_volume, '0008103E')[0]
            if 'SCANCO' in str(_manufacturer).upper():
                ima_index[_get_xct_generation(med_volume)].append(i)
            elif 'CBCT' in _series_description:
                 ima_index['cbct'].append(i)           
            else:
                ima_index['ct'].append(i)

    return ima_index


class CTConverterRoot(Converter):

    @classmethod
    def get_name(cls):
        return 'CTRoot'

    @classmethod
    def is_dataset_compatible(cls, med_volume: MedicalVolume):
        return _is_ct(med_volume)

class CTConverter(Converter):

    @classmethod
    def get_name(cls) -> str:
        return 'Conventional_CT'

    @classmethod
    def get_directory(cls) -> str:
        return 'ct'

    @classmethod
    def get_suffix(cls) -> str:
        return '_ct'

    @classmethod
    def is_dataset_compatible(cls, med_volume: MedicalVolume) -> bool:
        if not _is_ct(med_volume):
            return False
    
        ima_type_list = get_raw_tag_value(med_volume, '00080008')
        if any("COUNT" in item for item in ima_type_list):
            return False
            
        _series_description = get_raw_tag_value(med_volume, '0008103E')[0]
        if 'CBCT' in _series_description:
            return False    
        
        _manufacturer = get_raw_tag_value(med_volume, '00080070')[0]
        if 'SCANCO' in str(_manufacturer).upper():
            return False
    
        return True

    @classmethod
    def convert_dataset(cls, med_volume: MedicalVolume):
        #indices = _get_image_indices(med_volume)
        #med_volume_out = slice_volume_3d(med_volume, indices['ct'])

        med_volume.omids_header['KVP'] = get_raw_tag_value(med_volume, '00180060')[0]
        med_volume.omids_header['Exposure'] = get_raw_tag_value(med_volume, '00181152')[0]

        return med_volume


class PCCTConverter(Converter):

    @classmethod
    def get_name(cls):
        return 'Photon-Counting_CT'

    @classmethod
    def get_directory(cls):
        return 'ct'

    @classmethod
    def get_suffix(cls):
        return '_pcct'

    @classmethod
    def is_dataset_compatible(cls, med_volume: MedicalVolume):
        if not _is_ct(med_volume):
            return False

        ima_type_list = get_raw_tag_value(med_volume, '00080008')
        
        if not any("COUNT" in item for item in ima_type_list):
            return False

        return True

    @classmethod
    def convert_dataset(cls, med_volume: MedicalVolume):
        #indices = _get_image_indices(med_volume)
        #med_volume_out = slice_volume_3d(med_volume, indices['pcct'])

        med_volume.omids_header['KVP'] = get_raw_tag_value(med_volume, '00180060')[0]
        med_volume.omids_header['Exposure'] = get_raw_tag_value(med_volume, '00181152')[0]

        return med_volume


class CBCTConverter(Converter):

    @classmethod
    def get_name(cls):
        return 'Cone-beam_CT'

    @classmethod
    def get_directory(cls):
        return 'ct'

    @classmethod
    def get_suffix(cls):
        return '_cbct'

    @classmethod
    def is_dataset_compatible(cls, med_volume: MedicalVolume):
        if not _is_ct(med_volume):
            return False

        
        _series_description = get_raw_tag_value(med_volume, '0008103E')[0]
        if 'CBCT' not in _series_description:
            return False  

        return True

    @classmethod
    def convert_dataset(cls, med_volume: MedicalVolume):
        med_volume.omids_header['KVP'] = get_raw_tag_value(med_volume, '00180060')[0]

        return med_volume


class ScancoConverter(Converter):
    """
    Groups the Scanco HR-pQCT converters. Like CTConverterRoot, it writes nothing itself:
    its children (_XCTConverter, below) set the folder and file name of each image.
    """

    @classmethod
    def get_name(cls):
        return "HRpQCT"

    @classmethod
    def is_dataset_compatible(cls, med_volume: MedicalVolume):
        if not _is_ct(med_volume):
            return False

        return 'SCANCO' in str(get_raw_tag_value(med_volume, '00080070')[0]).upper()


class _XCTConverter(Converter):
    """
    Shared code of the HR-pQCT converters registered at the end of this file; not in the tree itself.
    Subclasses set:
        _generation: 'xcti', 'xctii' or 'hrpqct': output folder and file suffix.
        _derived_token: None for the image itself. For a derived AIM (mask, segmentation), the token in
            its file name (e.g. 'CORT_MASK'), which also gives its desc- label (desc-cortmask).
    Derived images are stored next to the image with their voxel values unchanged, until a standard
    for derived HR-pQCT data exists.
    """
    _generation: str  # set by each subclass
    _derived_token: Optional[str] = None

    @classmethod
    def get_name(cls):
        return cls._generation.upper() + (f'_{cls._derived_token}' if cls._derived_token else '')

    @classmethod
    def get_directory(cls):
        return cls._generation

    @classmethod
    def get_suffix(cls):
        if cls._derived_token is None:
            return f'_{cls._generation}'
        return f"_desc-{cls._derived_token.replace('_', '').lower()}_{cls._generation}"

    @classmethod
    def is_dataset_compatible(cls, med_volume: MedicalVolume):
        if _get_xct_generation(med_volume) != cls._generation:
            return False

        if cls._derived_token is None:
            return _test_ima_type(med_volume, "ORIGINAL")

        if not _test_ima_type(med_volume, "DERIVED"):
            return False
        # SeriesDescription holds the AIM file name, e.g. C0001592_CORT_MASK_UNCOMP
        aim_name = str(get_raw_tag_value(med_volume, '0008103E')[0]).upper()
        return f'_{cls._derived_token}_' in f'_{aim_name}_'

    @classmethod
    def convert_dataset(cls, med_volume: MedicalVolume):
        # Images and derived images get the same fields: a mask has no acquisition ('n/a') and identity
        # calibrations (slope 1, intercept 0), so its labels keep their values
        med_volume.omids_header["ImageType"] = "ORIGINAL" if cls._derived_token is None else "DERIVED"
        med_volume.omids_header["Modality"] = get_modality(med_volume)
        # all read before any is written: a written 'n/a' would be read back as ['n', 'a'] (split at '/')
        fields = {name: _raw_value_or_na(med_volume, tag) for name, tag in _XCT_JSON_FIELDS.items()}
        med_volume.omids_header.update(fields)
        return med_volume

CTConverterRoot.set_parent(RootConverter)
ScancoConverter.set_parent(CTConverterRoot)
CBCTConverter.set_parent(CTConverterRoot)
PCCTConverter.set_parent(CTConverterRoot)
CTConverter.set_parent(CTConverterRoot)

# One converter per HR-pQCT folder and image kind: 3 folders x (image + 3 derived) = 12
for _generation in (*_XCT_VOXEL_SIZE_MM, 'hrpqct'):
    for _derived_token in (None, *_SCANCO_DERIVED_TOKENS):
        type(f'{_generation.upper()}_{_derived_token or "IMAGE"}_Converter', (_XCTConverter,),
             {'_generation': _generation, '_derived_token': _derived_token}).set_parent(ScancoConverter)
