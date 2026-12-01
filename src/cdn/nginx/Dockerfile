FROM nginx:mainline
RUN apt-get update && apt-get install -y --no-install-recommends iperf3 iproute2 ethtool \
    && rm -rf /var/lib/apt/lists/*
COPY nginx.conf /etc/nginx/nginx.conf.template
# GZIP is substituted from the environment (config.COMPRESSION)
# offloads off so tc sees real MTU-sized packets (loss/rate per packet, not per 64KB chunk)
CMD ["sh", "-c", "ethtool -K eth0 tso off gso off gro off tx-udp-segmentation off 2>/dev/null; sed \"s/\\${GZIP}/${GZIP:-off}/\" /etc/nginx/nginx.conf.template > /etc/nginx/nginx.conf && iperf3 -s -D && exec nginx -g 'daemon off;'"]
