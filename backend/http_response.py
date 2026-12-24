"""Lossless HTTP transport, separate from numerical precision and time sampling."""
import gzip


def encode_body(body,content_type,accept_encoding):
    encoding=None
    accepts_gzip=False
    for item in accept_encoding.lower().split(','):
        pieces=[s.strip() for s in item.split(';')]
        if pieces[0]!='gzip':continue
        quality=1.
        for p in pieces[1:]:
            if p.startswith('q='):
                try:quality=float(p[2:])
                except ValueError:quality=0.
        accepts_gzip=quality>0
    if len(body)>200_000 and accepts_gzip and ('json' in content_type or 'text/' in content_type):
        body=gzip.compress(body,compresslevel=5,mtime=0)
        encoding='gzip'
    if len(body)>=4_500_000:
        raise ValueError('Response exceeds hosting transport limit; use Accept-Encoding: gzip or a smaller request')
    return body,encoding
