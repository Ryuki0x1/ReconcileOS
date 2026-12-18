FROM pgvector/pgvector:1.0.0-pg16
COPY init/01-roles-and-extensions.sh /docker-entrypoint-initdb.d/01-roles-and-extensions.sh
RUN sed -i 's/\r$//' /docker-entrypoint-initdb.d/01-roles-and-extensions.sh && chmod 755 /docker-entrypoint-initdb.d/01-roles-and-extensions.sh
