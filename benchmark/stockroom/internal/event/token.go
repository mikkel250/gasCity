package event

import "strings"

// splitFields splits a line on spaces and tabs. A double quote opens a quoted
// section that runs to the next unescaped double quote and may contain
// separators. It reports false when a quoted section never closes.
func splitFields(line string) ([]string, bool) {
	var fields []string
	i := 0
	for i < len(line) {
		if isSeparator(line[i]) {
			i++
			continue
		}
		start := i
		quoted := false
		for i < len(line) && (quoted || !isSeparator(line[i])) {
			switch {
			case quoted && line[i] == '\\' && i+1 < len(line):
				i++
			case line[i] == '"':
				quoted = !quoted
			}
			i++
		}
		if quoted {
			return nil, false
		}
		fields = append(fields, line[start:i])
	}
	return fields, true
}

func isSeparator(c byte) bool { return c == ' ' || c == '\t' }

// parseValue decodes the value part of an attribute token. A value is either
// bare (no double quote or backslash) or one quoted string in which \" and \\
// are the only escapes. Empty values are not allowed.
func parseValue(raw string) (string, bool) {
	if !strings.HasPrefix(raw, `"`) {
		return raw, raw != "" && !strings.ContainsAny(raw, `"\`)
	}
	if len(raw) < 2 || raw[len(raw)-1] != '"' {
		return "", false
	}
	inner := raw[1 : len(raw)-1]
	var value strings.Builder
	for i := 0; i < len(inner); i++ {
		switch inner[i] {
		case '"':
			return "", false
		case '\\':
			i++
			if i == len(inner) || (inner[i] != '"' && inner[i] != '\\') {
				return "", false
			}
		}
		value.WriteByte(inner[i])
	}
	return value.String(), value.Len() > 0
}

// FormatValue writes an attribute value so that parseValue reads it back: bare
// when it has no space, tab, double quote or backslash, otherwise quoted.
func FormatValue(value string) string {
	if value != "" && !strings.ContainsAny(value, " \t\"\\") {
		return value
	}
	var quoted strings.Builder
	quoted.WriteByte('"')
	for i := 0; i < len(value); i++ {
		if value[i] == '"' || value[i] == '\\' {
			quoted.WriteByte('\\')
		}
		quoted.WriteByte(value[i])
	}
	quoted.WriteByte('"')
	return quoted.String()
}
