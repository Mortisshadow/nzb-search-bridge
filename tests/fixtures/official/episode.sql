-- Only for a newly initialized, stopped CI Sonarr. No external metadata service.
INSERT INTO Series (Id,TvdbId,TvRageId,ImdbId,Title,TitleSlug,CleanTitle,Status,Images,Path,
 Monitored,SeasonFolder,Runtime,SeriesType,UseSceneNumbering,Year,Seasons,Actors,Ratings,Genres,
 SortTitle,QualityProfileId,Tags,Added,TvMazeId,OriginalLanguage)
VALUES (1,99000002,0,'tt99000002','Copper Valley','copper-valley','coppervalley',0,'[]',
 '/tv/Copper Valley',1,1,42,0,0,2024,'[{"seasonNumber":2,"monitored":true}]','[]','{}','[]',
 'copper valley',1,'[]',datetime('now'),0,1);
INSERT INTO Episodes (Id,SeriesId,SeasonNumber,EpisodeNumber,Title,EpisodeFileId,Monitored,
 AirDateUtc,AirDate,Ratings,Images,UnverifiedSceneNumbering,TvdbId,Runtime)
VALUES (1,1,2,7,'Fixture',0,1,'2024-12-01 00:00:00','2024-12-01','{}','[]',0,99000007,42);
