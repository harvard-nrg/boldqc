import os
import re
import sys
import json
import yaml
import yaxil
import logging
import argparse as ap
import subprocess as sp
import collections as col

logger = logging.getLogger(__name__)

SCAN_TYPE_PATTERN = '^BOLD$'

def do(args):
    if args.insecure:
        logger.warning('disabling ssl certificate verification')
        yaxil.CHECK_CERTIFICATE = False

    # load authentication data and set environment variables for ArcGet.py
    auth = yaxil.auth2(
        args.xnat_alias,
        args.xnat_host,
        args.xnat_user,
        args.xnat_pass
    )
    os.environ['XNAT_HOST'] = auth.url
    os.environ['XNAT_USER'] = auth.username
    os.environ['XNAT_PASS'] = auth.password
    # query BOLD scans
    with yaxil.session(auth) as ses:
        scans,refused,_ = query_bold(ses, args)

        # resolve --run to a scan number, or --scan to an ordinal run number,
        # or fall back to every BOLD run if neither was supplied
        if args.run is not None or args.scan is not None:
            if refused_scan(args.scan, refused, pattern(args)):
                logger.info(
                    'skipping scan %s of session %s, nothing will be '
                    'downloaded, exiting without error',
                    args.scan,
                    args.label
                )
                return
            run, scan_id = resolve(scans, run=args.run, scan=args.scan)
            args.run = run
            args.scan = scan_id
            selected = {run: {'bold': scan_id}}
        else:
            selected = scans

        for run,scansr in selected.items():
            logger.info('getting bold run=%s, scan=%s', run, scansr['bold'])
            get_bold(args, ses._auth, run, scansr['bold'], verbose=args.verbose)

def pattern(args):
    '''
    Return the XNAT scan type regular expression requested by ``args``.

    :param args: Parsed command line arguments
    :returns: Regular expression
    :rtype: str
    '''
    return getattr(args, 'scan_type_pattern', None) or SCAN_TYPE_PATTERN

def query_bold(ses, args, mod='bold'):
    '''
    Index the BOLD scans of an XNAT MR Session by ordinal run number, refusing
    any scan whose XNAT scan type does not match the scan type regular
    expression.

    :param ses: YAXIL session
    :param args: Parsed command line arguments
    :param mod: Modality to index the scans under
    :type mod: str
    :returns: Tuple of the indexed scans, a mapping of refused XNAT scan
        number to XNAT scan type, and the XNAT subject label
    :rtype: tuple
    '''
    expr = pattern(args)
    try:
        regex = re.compile(expr)
    except re.error as e:
        raise ScanTypeError(f'invalid scan type pattern "{expr}": {e}')
    scans = col.defaultdict(dict)
    refused = dict()
    subject_label = None
    run = 0
    for scan in ses.scans(label=args.label, project=args.project):
        subject_label = scan['subject_label']
        scan_id = str(scan['id'])
        scan_type = scan['type'] or ''
        if regex.search(scan_type):
            run += 1
            scans[run][mod] = scan_id
        else:
            refused[scan_id] = scan_type
            logger.debug(
                'refusing scan %s, scan type "%s" does not match "%s"',
                scan_id,
                scan_type,
                expr
            )
    logger.info('scan type pattern "%s" matched %s scan(s)', expr, run)
    if refused:
        logger.info(
            'refused %s scan(s) %s',
            len(refused),
            json.dumps(refused, indent=2)
        )
    logger.info(json.dumps(scans, indent=2))
    return scans, refused, subject_label

def refused_scan(scan, refused, expr=SCAN_TYPE_PATTERN):
    '''
    Return whether an explicitly requested XNAT scan number was refused
    because its XNAT scan type did not match the scan type regular
    expression. Refusing a scan is not an error, so this reports the refusal
    rather than raising.

    :param scan: XNAT scan number, or ``None``
    :type scan: str
    :param refused: Mapping of refused XNAT scan number to XNAT scan type
    :type refused: dict
    :param expr: Regular expression the scan type was tested against
    :type expr: str
    :returns: Whether the scan was refused
    :rtype: bool
    '''
    if scan is None:
        return False
    scan = str(scan).strip()
    if scan not in refused:
        return False
    logger.info(
        'refusing scan %s because its scan type "%s" does not match "%s"',
        scan,
        refused[scan],
        expr
    )
    return True

def resolve(scans, run=None, scan=None, mod='bold'):
    '''
    Resolve an ordinal run number and an XNAT scan number from one or the
    other.

    :param scans: Mapping of ordinal run number to a mapping of modality to
        XNAT scan number e.g., ``{1: {'bold': '14'}}``
    :type scans: dict
    :param run: Ordinal run number
    :type run: int
    :param scan: XNAT scan number
    :type scan: str
    :param mod: Modality within ``scans``
    :type mod: str
    :returns: Tuple of ordinal run number and XNAT scan number
    :rtype: tuple
    '''
    if run is not None and scan is not None:
        raise ResolutionError('cannot supply both a run and a scan number')
    if run is None and scan is None:
        raise ResolutionError('must supply either a run or a scan number')
    if not scans:
        raise ResolutionError(f'no {mod.upper()} scans were found')
    index = {
        int(key): str(value[mod])
        for key,value in scans.items()
        if mod in value
    }
    if scan is not None:
        scan = str(scan).strip()
        matches = [key for key,value in index.items() if value == scan]
        if not matches:
            raise ResolutionError(
                f'scan {scan} is not among the {mod.upper()} scans '
                f'{sorted(index.values(), key=_sortkey)}'
            )
        if len(matches) > 1:
            raise ResolutionError(
                f'scan {scan} maps to more than one run {sorted(matches)}'
            )
        run = matches[0]
        logger.info('resolved scan=%s to run=%s', scan, run)
        return run, scan
    run = int(run)
    if run not in index:
        raise ResolutionError(
            f'run {run} is not among the {mod.upper()} runs '
            f'{sorted(index.keys())}'
        )
    scan = index[run]
    logger.info('resolved run=%s to scan=%s', run, scan)
    return run, scan

def _sortkey(scan):
    return (0, int(scan), '') if scan.isdigit() else (1, 0, scan)

class ResolutionError(Exception):
    pass

class ScanTypeError(Exception):
    pass

def get_bold(args, auth, run, scan, verbose=False):
    config = {
        'func': {
            'bold': [
                {
                    'run': int(run),
                    'scan': scan
                }
            ]
        }
    }
    config = yaml.safe_dump(config)
    cmd = [
        'ArcGet.py',
        '--label', args.label,
        '--output-dir', args.bids_dir,
        '--output-format', 'bids',
    ]
    if args.project:
        cmd.extend([
            '--project', args.project
        ])
    if args.insecure:
        cmd.extend([
            '--insecure'
        ])
    if args.in_mem:
        cmd.extend([
            '--in-mem'
        ])
    cmd.extend([
        '--config', '-'
    ])
    os.environ['XNAT_JSESSION'] = auth.cookie['JSESSIONID']
    if verbose:
        cmd.append('--debug')
    logger.info(sp.list2cmdline(cmd))
    sp.check_output(cmd, input=config.encode('utf-8'))

