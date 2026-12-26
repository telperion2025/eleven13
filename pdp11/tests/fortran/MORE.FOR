C     MORE OF THE LANGUAGE
      PROGRAM TESTD
      IMPLICIT INTEGER*2 (A-B), REAL(I), LOGICAL (Q)
      INTEGER*4 LONG
      INTEGER W(2,3,4),HOL
      REAL MEAN,LIST(10)
      BYTE CH,STR(8),MSG(20)
      COMMON /SHARE/ KK(3),QFLAG
      DATA W/24*7/,HOL/'AB'/,STR/8*'X'/,(LIST(K),K=1,10,2)/5*1.5/
      DATA LIST(2),LIST(4)/2.5,3.5/,CH/"101/
      I=1.5
      A=3.7
      LONG=1234
      W(2,3,4)=99
      W(1,2,3)=W(2,3,4)-A
      TYPE 10,I,A,LONG,W(2,3,4),W(1,2,3),W(1,1,1),HOL,STR,CH,LIST
10    FORMAT(1X,F5.2,5I6,1X,A2,1X,8A1,1X,A1/1X,10F6.2)
      KK(1)=5
      QFLAG=.TRUE.
      CALL FILL(W,2,3,4)
      TYPE 11,W
11    FORMAT(1X,12I4)
      TYPE *,MEAN(LIST,4),QFLAG,KK
      K=0
12    K=K+1
      IF(K.LT.5) GO TO 12
      TYPE *,K
      DO 20 K=1,3
      DO 20 L=K,3
      IF(L.EQ.2) GO TO 20
      TYPE *,K,L
20    CONTINUE
      CALL SCOPY('HELLO',MSG)
      CALL CONCAT(MSG,' WORLD',MSG)
      N=LEN(MSG)
      TYPE 13,N,(MSG(K),K=1,N)
13    FORMAT(' LEN',I3,':',20A1)
      TYPE 14,(K,LIST(K),K=1,3)
14    FORMAT(2(I3,F7.3,3X))
      TYPE 15,-1,"177777,7
15    FORMAT(1X,I6,O8,I8)
      ENCODE(5,16,MSG)42
16    FORMAT(I5)
      MSG(6)=0
      TYPE 17,(MSG(K),K=1,5)
17    FORMAT(1X,5A1)
      K=5
      J=K/2*2+MOD(K,2)-IABS(-K)
      TYPE *,J,-K**2,(-K)**2,K.AND.3,K.OR.8,.NOT.K
      X=.5
      Y=X**K+EXP(1.)-ALOG(10.)*COS(0.)+SQRT(2.)
      TYPE *,Y,Y.GT.X,FLOAT(K)/2,K/2.
      IF(X)1,2,3
1     STOP 1
2     STOP 2
3     PAUSE 'CONTINUE'
      CALL EXIT
      END
      SUBROUTINE FILL(M,I1,I2,I3)
      INTEGER M(I1,I2,I3)
      N=0
      DO 1 K=1,I3
      DO 1 J=1,I2
      DO 1 I=1,I1
      N=N+1
1     M(I,J,K)=N*(-1)**N
      END
      REAL FUNCTION MEAN(X,N)
      DIMENSION X(N)
      LOGICAL QFLAG
      COMMON /SHARE/ KK(3),QFLAG
      S=0
      DO 1 I=1,N
1     S=S+X(I)
      MEAN=S/N
      KK(2)=KK(1)*2
      QFLAG=.NOT.QFLAG
      END
