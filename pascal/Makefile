# The Free Pascal version of eleven13. It needs only the compiler: fpc 3.2 or later.

FPC ?= fpc
FLAGS = -Fusrc -vw -l-
UNITS = $(wildcard src/*.pas)

.PHONY: all test-tools clean

all: build/eleven13

build/eleven13: eleven13.pas $(UNITS)
	mkdir -p build/release
	$(FPC) $(FLAGS) -O3 -FUbuild/release -o$@ eleven13.pas

# With range and overflow checks, for pdp11/tests/test_pascal_port.py
test-tools: build/lockstep build/eleven13-checked

build/eleven13-checked: eleven13.pas $(UNITS)
	mkdir -p build/checked
	$(FPC) $(FLAGS) -O1 -Cr -Co -gl -FUbuild/checked -o$@ eleven13.pas

build/lockstep: tests/lockstep.pas $(UNITS)
	mkdir -p build/checked
	$(FPC) $(FLAGS) -O1 -Cr -Co -gl -FUbuild/checked -o$@ tests/lockstep.pas

clean:
	rm -rf build
