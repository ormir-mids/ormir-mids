#!/usr/bin/env python3
import argparse
from pathlib import Path

from .dcm2omids import parse_patient_name
from .utils.headers import get_raw_tag_value
from .utils.io import save_omids, scanco_files
from .utils.scanco import convert_volume, read_scanco


def convert_scanco_to_ormirmids(
    input_folder,
    output_folder,
    anonymize="anon",
    recursive=False,
    session=None,
    series_number=False,
    save_patient_json=True,
    save_extra_json=True,
):
    """
    Convert Scanco AIM and ISQ files to ORMIR-MIDS format, one file at a time.

    Parameters:
    - input_folder (str): Path to the input folder with Scanco files.
    - output_folder (str): Path to the output folder where results will be saved.
    - anonymize (str): Pseudonym for patient name (default: 'anon').
    - recursive (bool): Not supported: only the files in input_folder are converted (default: False).
    - session (str): Session ID, added to folder and file names (default: none).
    - series_number (bool): Add the series number (the Scanco measurement index) to file names (default: False).
    - save_patient_json (bool): Save the patient json file (default: True).
    - save_extra_json (bool): Save the extra json file (default: True).
    """
    if recursive:
        raise NotImplementedError("Subfolders are not supported: convert each folder separately")

    for scanco_file in scanco_files(input_folder):
        med_volume = read_scanco(scanco_file)
        if anonymize:
            patient_name = anonymize
        else:
            patient_name = parse_patient_name(med_volume.patient_header["PatientName"])

        converted = False
        for converter_class, converted_volume in convert_volume(med_volume):
            nii_file = Path(output_folder) / (converter_class.get_file_path(patient_name, session) + ".nii.gz")
            if series_number:
                nii_file = nii_file.with_name(f'{get_raw_tag_value(med_volume, "00200011")[0]:03d}_{nii_file.name}')
            save_omids(str(nii_file), converted_volume, save_patient_json, save_extra_json)
            print("Volume", med_volume.volume.shape, med_volume.path, "saved with", converter_class.get_name())
            converted = True

        if converted:
            print("Dataset converted successfully")
        else:
            print("No compatible converter found for dataset", med_volume.path)


def main():
    parser = argparse.ArgumentParser(description="Convert Scanco AIM and ISQ files to ORMIR-MIDS format")
    parser.add_argument("input_folder", type=str, help="Input folder")
    parser.add_argument("output_folder", type=str, help="Output folder")
    parser.add_argument("--anonymize", "-a", const="anon", metavar="pseudo_name", dest="anonymize", type=str, nargs="?", help="Use the pseudo_name (default: anon) as patient name")
    parser.add_argument("--series-number", "-s", action="store_true", help="Add series number to file name")
    parser.add_argument("--disable-patient-json", "-p", action="store_true", help="Avoid saving patient json file")
    parser.add_argument("--disable-extra-json", "-e", action="store_true", help="Avoid saving extra json file")
    parser.add_argument("--session", metavar="session_id", type=str, nargs=1, help="Specify the session ID to use (default: none)")

    args = parser.parse_args()

    convert_scanco_to_ormirmids(
        args.input_folder,
        args.output_folder,
        args.anonymize,
        False,
        args.session[0] if args.session else None,
        args.series_number,
        not args.disable_patient_json,
        not args.disable_extra_json,
    )


if __name__ == "__main__":
    main()
