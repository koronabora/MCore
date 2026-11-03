"""A hybrid torrent has two hashes; get_best() can change after metadata arrives."""


def keys(hashes):
    result = {str(hashes.get_best())}  # Includes historical truncated v2 keys.
    if hashes.has_v1():
        result.add(str(hashes.v1))
    if hashes.has_v2():
        result.add(str(hashes.v2))
    return result


def validate(key, hashes):
    if key not in keys(hashes):
        raise ValueError('Torrent metadata does not match requested identity')
