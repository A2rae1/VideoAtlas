FROM eclipse-temurin:17-jre-jammy
WORKDIR /app
COPY control/target/videoatlas-control-0.1.0.jar /app/control.jar
ENV ATLAS_BIND=0.0.0.0 ATLAS_DATA=/data/control
EXPOSE 8096
ENTRYPOINT ["java","-Xms64m","-Xmx384m","-jar","/app/control.jar"]
