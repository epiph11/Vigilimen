# jump - the vendor's only door (ADR-021). Build context is plant/ :  docker compose --profile remote build jump
# TRANCHE 3 (14 Dec 2026): sshd, the session wrapper and the entrypoint are WRITTEN. NOT BUILT, NOT RUN in Docker.
FROM alpine:3.20@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc
# openssh-server: the daemon (ADR-021 point 2, to confirm). openssh-keygen: host key, and reading the certificate in session.py.
# postgresql16-client: the one client the wrapper runs. python3: the wrapper itself. No other shell tool is added on purpose;
# busybox's sh stays because sshd needs a shell to run the forced command, and the vendor never gets one (see session.py).
RUN apk add --no-cache openssh-server openssh-keygen postgresql16-client python3 \
 && addgroup -g 10005 vendor && adduser -D -u 10005 -G vendor -s /bin/sh vendor \
 && mkdir -p /etc/ssh/runtime /opt
COPY jump/sshd_config /etc/ssh/sshd_config
COPY jump/session.py /opt/session.py
COPY jump/entrypoint.sh /opt/entrypoint.sh
USER 10005:10005
EXPOSE 2222
CMD ["/opt/entrypoint.sh"]
