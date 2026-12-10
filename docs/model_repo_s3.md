# Model Repo S3-compatible storage

This is an optional manual deployment scenario. The default
`just test gen3_ai_model_repo` workflow uses isolated PostgreSQL and local
filesystem storage; it does not require SeaweedFS or another external S3
service.
[SeaweedFS](https://github.com/seaweedfs/seaweedfs) is an object-storage
system with an S3-compatible gateway. See the [official S3 gateway
documentation](https://github.com/seaweedfs/seaweedfs/wiki/Amazon-S3-API) for
installation and configuration details.
For a disposable local example, create a temporary identity outside the
repository and start SeaweedFS on its default S3 port:
```bash
DEV_ACCESS_KEY=development # pragma: allowlist secret
DEV_SECRET_KEY=development # pragma: allowlist secret
cat >/tmp/gen3-seaweedfs-s3.json <<EOF
{"identities":[{"name":"model-repo-dev","credentials":[{"accessKey":"${DEV_ACCESS_KEY}","secretKey":"${DEV_SECRET_KEY}"}],"actions":["Admin","Read","List","Write"]}]}
EOF
docker run --name gen3-seaweedfs \
  -p 8333:8333 -p 9333:9333 -p 8888:8888 \
  -v /tmp/gen3-seaweedfs-s3.json:/etc/seaweedfs/s3.json:ro \
  -d chrislusf/seaweedfs:latest server -s3 \
  -s3.config=/etc/seaweedfs/s3.json -dir=/data
AWS_ACCESS_KEY_ID=development AWS_SECRET_ACCESS_KEY=development \
  aws --endpoint-url http://127.0.0.1:8333 s3 mb s3://model-repo
```
Configure the service with the same bucket, endpoint, credentials, and
region:
```dotenv
STORAGE_PROVIDER=s3
S3_ENDPOINT_URL=http://127.0.0.1:8333
S3_ACCESS_KEY_ID=development
S3_SECRET_ACCESS_KEY=development
S3_BUCKET=model-repo
S3_REGION=us-east-1
STORAGE_CREATE_BUCKET_IF_MISSING=true
```
Restart the service after changing `.env`. Use the real HF client examples in
the service README with a fresh repository ID. Remove only this named
disposable container when finished:
```bash
docker rm -f gen3-seaweedfs
```
For production, prefer the deployment's workload or instance credentials and
follow its S3-compatible provider's security and lifecycle documentation.
