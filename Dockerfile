FROM apache/spark:3.5.1
USER root
WORKDIR /repo
COPY warehouse/graph/requirements.txt /tmp/graph.txt
COPY warehouse/relational/requirements.txt /tmp/relational.txt
RUN python3 -m pip install --no-cache-dir -r /tmp/graph.txt -r /tmp/relational.txt
USER spark
ENV PYTHONPATH=/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.7-src.zip
ENTRYPOINT ["python3", "ui/server.py", "--host", "0.0.0.0"]
