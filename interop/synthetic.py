"""Generated data only; never reads private images or patient records."""
import io
import uuid
import numpy as np
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, SecondaryCaptureImageStorage, generate_uid


def message(event='A04', mrn='SYN-1001', control=None):
    control = control or uuid.uuid4().hex
    pv1 = ['PV1'] + [''] * 19
    pv1[1], pv1[2], pv1[7], pv1[19] = '1', 'I' if event == 'A01' else 'O', 'SYN-DOC1^Demo^Doctor', 'SYN-VISIT1'
    return ('MSH|^~\\&|DEMO-HIS|DEMO-LAB|ONCOSENSE|LAB|20260101120000||ADT^' + event + '|' + control + '|T|2.5.1\r'
            'PID|1||' + mrn + '^^^ONCOSENSE^MR||Synthetic^Demo||19800101|F\r' + '|'.join(pv1) + '\r')


def dicom_bytes():
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = SecondaryCaptureImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=meta, preamble=b'\0' * 128)
    ds.SOPClassUID, ds.SOPInstanceUID = meta.MediaStorageSOPClassUID, meta.MediaStorageSOPInstanceUID
    ds.PatientID, ds.PatientName = 'SYN-1001', 'Synthetic^Demo'
    ds.StudyInstanceUID, ds.SeriesInstanceUID = generate_uid(), generate_uid()
    ds.Modality, ds.StudyDescription = 'OT', 'SYNTHETIC geometric phantom, not a mammogram'
    ds.PatientIdentityRemoved, ds.DeidentificationMethod = 'YES', 'Entire dataset generated from code'
    ds.StudyDate, ds.StudyTime = '20260101', '120000'
    ds.SeriesNumber, ds.InstanceNumber = 1, 1
    ds.Rows = ds.Columns = 128
    ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, 'MONOCHROME2'
    ds.BitsAllocated = ds.BitsStored = 16
    ds.HighBit, ds.PixelRepresentation = 15, 0
    y, x = np.ogrid[:128, :128]
    ds.PixelData = (((x - 64)**2 + (y - 64)**2 < 30**2) * 2000).astype('uint16').tobytes()
    buffer = io.BytesIO()
    ds.save_as(buffer, enforce_file_format=True)
    return buffer.getvalue()
