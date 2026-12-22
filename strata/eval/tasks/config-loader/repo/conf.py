class ConfigError(Exception):
    pass


def load(path):
    result, section = {}, ""
    with open(path) as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("["):
                section = line.strip("[]")
                continue
            key, value = line.split("=")
            result.setdefault(section, {})[key.strip()] = value.strip()
    return result
