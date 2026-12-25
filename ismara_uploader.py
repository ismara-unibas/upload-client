""" Uploads files to ISMARA webserver """

import argparse
import json
import logging
import os
import re
import requests
import time
import sys

BASE_URL = "https://ismara.unibas.ch/mara"
UPLOAD_URL = BASE_URL + "/upload"
RUN_URL = BASE_URL + "/run"
SAVE_JSON_URL = BASE_URL + "/save_json"
GET_SD_URL = BASE_URL + "/get_sd"
# (connect, read) timeouts in seconds for every request
TIMEOUT = (10, 600)
MAX_RETRIES = 20

# the same rules as on the ISMARA server: other files are rejected there
ALLOWED_EXTENSIONS = (".zip", ".tar", ".tgz", ".tar.gz", ".tar.bz2",
                      ".fastq", ".fq", ".fastq.gz", ".fq.gz",
                      ".bed", ".bed.gz", ".bam", ".bam.gz", ".sam", ".sam.gz",
                      ".cel", ".cel.gz")
SAFE_FILENAME_RE = re.compile(r"[A-Za-z0-9_. ()\[\]{}+\-]+\Z")
SRR_RE = re.compile(r"^SRR\d+(\s+\S+)?")
URL_RE = re.compile(r"^(http://|https://|ftp://)")
SAVE_DIR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}\Z")


def main():
    parser = argparse.ArgumentParser(
        description='Uploads files to ISMARA webserver. Please take in account that fastq support is not implemented for hg18 and mm9 genome versions.')
    parser.add_argument('-e',
                        help='email address',
                        dest='email',
                        default='')
    parser.add_argument('-p',
                        help='project name',
                        dest='project',
                        default='')
    parser.add_argument('-t',
                        help='data type',
                        dest="data_type",
                        choices=['microarray', 'rnaseq', 'chipseq'],
                        default='rnaseq')
    parser.add_argument('-o',
                        help='Organism id: human, mouse, rat, zebrafish, yeast, ecoli, arabidopsis or genome versions: hg18, hg19 or hg38 for human, mm9, mm10, mm39 for mouse, rn6 for rat, e_coli for E.coli, sacSer2 for yeast, arTal for Arabidopsis thaliana, dr11 for zebrafish.',
                        dest='organism',
                        choices=["human", "mouse", "rat", "zebrafish", "yeast", "ecoli", "arabidopsis", 'hg18', 'mm9', 'hg19', 'mm10', "rn6", "e_coli_v2", "arTal", "sacSer2", "dr11", "hg38", "mm39"],
                        default='hg38')

    parser.add_argument('--mirna',
                        help='Run with miRNA',
                        dest='use_mirna',
                        action='store_true',
                        default=False)

    parser.add_argument('--file-list',
                        help="list of files, ascii text, one line per file path. Supported file formats: .CEL, .FASTQ, .BAM, .BED, .SAM.",
                        dest="file_list",
                        required=True)

    args = parser.parse_args()

    # check the file list before anything is uploaded
    file_sizes = {}
    with open(args.file_list) as fin:
        files = [line.strip() for line in fin if line.strip() != '']
    errors = []
    for myfile in files:
        if SRR_RE.match(myfile) or URL_RE.match(myfile):
            continue
        if not os.path.isfile(myfile):
            errors.append("File %s does not exist." % myfile)
            continue
        error = check_file_name(os.path.basename(myfile))
        if error:
            errors.append("File %s: %s" % (myfile, error))
            continue
        file_sizes[myfile] = "%.4f GB"  % (os.path.getsize(myfile)/1024./1024./1024.)
    if not files:
        errors.append("File list %s is empty." % args.file_list)
    if errors:
        sys.exit("Error: nothing was uploaded.\n" + "\n".join(errors))
    logging.warning("File list check complete.")

    # init session
    upload_session = requests.Session()
    upload_session.verify = True
    save_dir = get_sd(upload_session)

    # save user parameters
    organism_map = {"human": "hg38",
                    "mouse": "mm39",
                    "rat": "rn6",
                    "zebrafish": "dr11",
                    "yeast": "sacSer2",
                    "ecoli": "e_coli_v2",
                    "arabidopsis": "arTal"}
    if args.organism in organism_map:
        organism = organism_map[args.organism]
    else:
        organism = args.organism

    job_data = {"email": args.email,
                "project": args.project,
                "type": args.data_type,
                "organism": organism,
                "mirna":  str(args.use_mirna).lower(),
                "files": file_sizes,
                "submission": "uploader"}
    if job_data["organism"] in ["hg19", 'mm10', "hg38", "mm39"]:
        job_data["organism"] += "_f5"

    # save job parameters in advance
    try:
        r = upload_session.post(SAVE_JSON_URL,
                                data={"sd": save_dir,
                                      "data": json.dumps(job_data)},
                                timeout=TIMEOUT)
        if not r.text.startswith("Success"):
            logging.warning("Could not save user parameters: %s", r.text.strip())
    except Exception:
        logging.warning("Error: Could not save user parameters!\n%s!", str(sys.exc_info()))

    srr_list = []
    url_list = []
    upload_counter = 1
    for f in files:
        if SRR_RE.match(f):
            srr_list.append(f)
            continue
        if URL_RE.match(f):
            url_list.append(f)
            continue
        logging.warning("Uploading %s (%d/%d)." % (f, upload_counter, len(files)))
        with open(f, 'rb') as fin:
            index = 0
            file_name = os.path.basename(f)
            for chunk_index, chunk in enumerate(read_in_chunks(fin)):
                upload_chunk(upload_session, save_dir, file_name, chunk, chunk_index, index)
                index += len(chunk)
        logging.warning("Finished uploading %s (%d/%d)." % (f, upload_counter, len(files)))
        upload_counter += 1


    # init job run after upload
    email = args.email
    project = args.project
    data_type = args.data_type
    use_mirna = str(args.use_mirna).lower()
    r = upload_session.post(RUN_URL, data={"sd": save_dir,
                                           "email": email,
                                           "project": project,
                                           "type": data_type,
                                           "method": "ismara_uploader",
                                           "organism": job_data["organism"],
                                           "url_list": "\n".join(url_list),
                                           "srr_list": "\n".join(srr_list),
                                           "mirna": use_mirna},
                            timeout=TIMEOUT)
    answer = r.text.strip()
    if r.status_code != 200 or not answer.startswith("/ISMARA/"):
        sys.exit("Error: the job was not started: %s (HTTP %d)\n"
                 "Please report this id to ISMARA administrators: %s" % (answer[:500], r.status_code, save_dir))
    print("\n>>>>>>>>>>\nHere is link to your submission:\n    https://ismara.unibas.ch%s" % answer)


def check_file_name(file_name):
    """ Return an error message if the server would reject this file name, else '' """
    if not file_name.lower().endswith(ALLOWED_EXTENSIONS):
        return "unsupported file type, allowed are: %s" % ", ".join(ALLOWED_EXTENSIONS)
    if file_name.startswith(".") or len(file_name) > 254 or not SAFE_FILENAME_RE.match(file_name):
        return "file name may contain only letters A-Z a-z, digits, spaces and _ . ( ) [ ] { } + -, and must not start with a dot"
    return ''


def upload_chunk(mysession, save_dir, file_name, chunk, chunk_index, offset):
    """ Upload one chunk of a file. The byte offset lets the server cut the file
    before appending, so a retried chunk is never stored twice. """
    error = ''
    for i in range(MAX_RETRIES):
        try:
            r = mysession.post(UPLOAD_URL,
                               files={"files[]": (file_name, chunk)},
                               data={"sd": save_dir,
                                     "dzchunkindex": str(chunk_index),
                                     "dzchunkbyteoffset": str(offset)},
                               timeout=TIMEOUT)
            r.raise_for_status()
            answer = r.json()['files'][0]
            if answer['error']:
                # the server refused the file: retrying will not help
                sys.exit("Error: the server rejected %s: %s\nNothing was submitted. Job id: %s"
                         % (file_name, answer['error'], save_dir))
            if int(answer['size']) == offset + len(chunk):
                return
            error = "file size on the server is %s, expected %d" % (answer['size'], offset + len(chunk))
        except (requests.RequestException, ValueError, KeyError, IndexError):
            error = str(sys.exc_info()[1])
        logging.warning("Connection problem: %s!!!\nRetrying to re-upload data. Retry %d", error, i+1)
        time.sleep(i * 60)
    sys.exit("Could not upload %s: %s\nNothing was submitted. Please report this id to ISMARA administrators: %s"
             % (file_name, error, save_dir))


def get_sd(mysession):
    """ get name of working directory for a project """
    res = mysession.get(GET_SD_URL, timeout=TIMEOUT)
    res.raise_for_status()
    save_dir = res.text.strip()
    if not SAVE_DIR_RE.match(save_dir):
        sys.exit("Error: unexpected answer from the ISMARA server: %s" % save_dir[:500])
    return save_dir


def read_in_chunks(file_object, chunk_size=50000000):
    """ Read file in chuncks """
    while True:
        data = file_object.read(chunk_size)
        if not data:
            break
        yield data


if __name__ == "__main__":
    main()
