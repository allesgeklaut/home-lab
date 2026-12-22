import os


class ConfigError(Exception):
    pass


def load(path):
    result = {}

    def read(file, stack):
        real = os.path.realpath(file)
        if real in stack:
            raise ConfigError(f"include cycle at {file}")
        try:
            with open(real) as handle:
                lines = handle.read().splitlines()
        except OSError as error:
            raise ConfigError(str(error))
        section = ""
        for number, line in enumerate(lines, 1):
            line = line.strip()
            if not line or line[0] in "#;":
                continue
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1]
                result.setdefault(section, {})
            elif line.startswith("include "):
                read(os.path.join(os.path.dirname(real), line[8:].strip()), stack + [real])
            elif "=" in line:
                key, value = (p.strip() for p in line.split("=", 1))
                if len(value) >= 2 and value[0] == value[-1] == '"':
                    value = value[1:-1]
                result.setdefault(section, {})[key] = value
            else:
                raise ConfigError(f"{os.path.basename(real)}:{number}: bad line")

    read(os.fspath(path), [])
    done = {}

    def resolve(section, key, stack):
        if (section, key) in done:
            return done[section, key]
        if (section, key) in stack:
            raise ConfigError("reference cycle")
        try:
            text = result[section][key]
        except KeyError:
            raise ConfigError(f"unknown reference {section}.{key}")
        out, i = "", 0
        while i < len(text):
            if text.startswith("$$", i):
                out, i = out + "$", i + 2
            elif text.startswith("${", i):
                end = text.find("}", i)
                if end < 0:
                    raise ConfigError("unterminated reference")
                name = text[i + 2:end]
                other, _, k = name.rpartition(".") if "." in name else (section, "", name)
                out += resolve(other, k, stack + [(section, key)])
                i = end + 1
            else:
                out, i = out + text[i], i + 1
        done[section, key] = out
        return out

    return {s: {k: resolve(s, k, []) for k in keys} for s, keys in result.items()}
