FROM docker.elastic.co/elasticsearch/elasticsearch:8.17.7

ARG ELASTICSEARCH_IK_PLUGIN_SHA256

COPY --chown=elasticsearch:root vendor/elasticsearch-plugins/elasticsearch-analysis-ik-8.17.7.zip \
    /tmp/elasticsearch-analysis-ik-8.17.7.zip

RUN test -n "${ELASTICSEARCH_IK_PLUGIN_SHA256}" \
    && echo "${ELASTICSEARCH_IK_PLUGIN_SHA256}  /tmp/elasticsearch-analysis-ik-8.17.7.zip" \
        | sha256sum --check --strict \
    && /usr/share/elasticsearch/bin/elasticsearch-plugin install \
        --batch \
        "file:///tmp/elasticsearch-analysis-ik-8.17.7.zip" \
    && rm -f /tmp/elasticsearch-analysis-ik-8.17.7.zip
