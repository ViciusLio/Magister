# The Codespace image: the Dev Containers Python image, minus its yarn apt source, whose signing
# key is missing upstream (apt-get update fails, and with it the Docker-in-Docker feature).
FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm
RUN rm -f /etc/apt/sources.list.d/yarn.list
