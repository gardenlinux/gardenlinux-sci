FROM ghcr.io/gardenlinux/builder:b1bd42a6b2fd333a7e1f109d53a213fe5df5a70e@sha256:3bd3871475c55a54be844063fae4e83ea30522182dd0463595ff1701bea59c47

RUN sed 's/version="$2"/version=\$(echo \$2 | cut -d. -f 1-2)/' -i /builder/bootstrap
