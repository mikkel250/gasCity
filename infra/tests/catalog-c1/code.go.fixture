package main

import "regexp"

var catalogCode = regexp.MustCompile(`^[A-Z]{2}-[0-9]{3}$`)

func validCatalogCode(code string) bool {
	return catalogCode.MatchString(code)
}
