# Desarrollo
docker compose -f docker-compose.dev.yml up

# Producción (Portainer lo gestiona, pero manualmente sería)
docker compose up -d


#Instrucciones para crear la imagen final para Docker Hub

docker build -t fsegea/mywifi:latest .
docker login
docker push fsegea/mywif:latest
