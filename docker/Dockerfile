FROM ubuntu:24.04

LABEL maintainer="UIU Cloud Computing Research Team"
LABEL description="VM vs Docker Performance Benchmark"

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        nginx \
        sysbench \
        curl && \
    rm -rf /var/lib/apt/lists/*

COPY index.html /var/www/html/index.html
COPY nginx.conf /etc/nginx/nginx.conf

EXPOSE 80

CMD ["nginx", "-g", "daemon off;"]
