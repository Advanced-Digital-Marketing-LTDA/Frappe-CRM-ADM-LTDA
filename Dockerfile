# syntax=docker/dockerfile:1
# Frappe CRM for Advanced Digital Marketing LTDA's client businesses: Frappe's own Frappe CRM image with this repository's adm_crm app added.
# The base image is built by Frappe CRM's release workflow with frappe_docker's layered Containerfile
# (Frappe Framework 16.65.0, Frappe CRM 16.9.0) and pinned by digest, so a rebuild gives the same CRM.
# To upgrade Frappe CRM, change the tag and digest to a newer release, then redeploy: the migrate service
# runs the database migrations.
FROM ghcr.io/frappe/crm:v16.9.0@sha256:6075fea5d8532b37c6a99a1a4fbaf976a85e687056976d1a95f09e0f52f235bc
USER frappe

WORKDIR /home/frappe/frappe-bench
COPY --chown=frappe:0 apps/adm_crm apps/adm_crm
# Install the app into the bench, list it after crm (its /crm page must win over Frappe CRM's), and link its
# static files where the image keeps the other apps' assets.
RUN env/bin/pip install --no-cache-dir --no-deps -e apps/adm_crm \
    && printf 'frappe\ncrm\nadm_crm\n' > sites/apps.txt \
    && ln -s /home/frappe/frappe-bench/apps/adm_crm/adm_crm/public assets/adm_crm \
    && chmod -R g=u apps/adm_crm
# nginx in the frontend service reads this with the frappe.conf that frappe_docker generates at startup. The
# zz- keeps it after frappe.conf, whose map_hash_bucket_size nginx refuses once a map has been read.
COPY --chown=frappe:0 nginx/asset-cache.conf /etc/nginx/conf.d/zz-asset-cache.conf
# Drop Frappe CRM's service worker. Its scope is /assets/crm/frontend/, so it never serves a CRM page, yet
# each new browser downloads all of the app's files to fill its cache. The build stops if a newer
# Frappe CRM no longer has this script tag; remove this step then.
RUN grep -q 'src="/assets/crm/frontend/registerSW.js"' apps/crm/crm/www/crm.html \
    && sed -i 's#<script[^>]*src="/assets/crm/frontend/registerSW.js"[^>]*></script>##' apps/crm/crm/www/crm.html \
    && ! grep -q 'registerSW.js' apps/crm/crm/www/crm.html
