import os
import re
import json
import yaml
import yaxil
import logging
import yaxil.bids
import argparse as ap
import subprocess as sp
import boldqc.cli.get
import boldqc.cli.process
import collections as col
import yaxil.bids

logger = logging.getLogger(__name__)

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
        scans = col.defaultdict(dict)
        subject_label = None
        run = 0
        for scan in ses.scans(label=args.label, project=args.project):
            subject_label = scan['subject_label']
            scan_id = scan['id']
            scan_type = scan['type']
            if scan_type == 'BOLD':
                run += 1
                scans[run]['bold'] = scan_id

        logger.info(json.dumps(scans, indent=2))

        # resolve --run to a scan number, or --scan to an ordinal run number
        run, scan_id = boldqc.cli.get.resolve(
            scans,
            run=args.run,
            scan=args.scan
        )
        args.run = run
        args.scan = scan_id

        logger.info('getting bold run=%s, scan=%s', run, scan_id)
        boldqc.cli.get.get_bold(
            args,
            ses._auth,
            run,
            scan_id,
            verbose=args.verbose
        )
        bids_ses_label = yaxil.bids.legal.sub('', args.label)
        bids_sub_label = yaxil.bids.legal.sub('', subject_label)
        args.sub = bids_sub_label
        args.ses = bids_ses_label
        logger.debug(f'sub=sub-{args.sub}, ses=ses-{args.ses}')
        args.jsession = ses._auth.cookie['JSESSIONID']
        boldqc.cli.process.do(args)
