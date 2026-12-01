FROM caddy:2
RUN apk add --no-cache ethtool iperf3
COPY Caddyfile /etc/caddy/Caddyfile
# offloads off so tc sees real MTU-sized packets (loss/rate per packet, not per 64KB chunk)
CMD ["sh", "-c", "ethtool -K eth0 tso off gso off gro off tx-udp-segmentation off 2>/dev/null; iperf3 -s -D && exec caddy run --config /etc/caddy/Caddyfile"]
