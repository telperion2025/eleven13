C     ROOTS: WHERE IS X**3 + A*X**2 + B*X + C = 0? NEWTON'S METHOD FINDS
C     ONE ROOT, AND WHAT IS LEFT IS A QUADRATIC EQUATION.
C
      TYPE 10
10    FORMAT(' X**3 + A*X**2 + B*X + C = 0')
20    TYPE 30
30    FORMAT('$A, B, C (CTRL/Z TO STOP)? ')
      READ(5,*,END=99) A,B,C
      X=1.+AMAX1(ABS(A),ABS(B),ABS(C))
      DO 40 N=1,100
      F=((X+A)*X+B)*X+C
      D=(3.*X+2.*A)*X+B
      IF(D.EQ.0.) D=1.E-3
      STEP=F/D
      X=X-STEP
      IF(ABS(STEP).LE.1.E-6*ABS(X)) GO TO 60
40    CONTINUE
      TYPE 50
50    FORMAT(' NOT FOUND IN 100 STEPS')
      GO TO 20
60    TYPE 70,X,N
70    FORMAT(' X =',F12.5,6X,'(',I2,' STEPS)')
C     X**2 + P*X + Q
      P=X+A
      Q=P*X+B
      D=P*P/4.-Q
      S=SQRT(ABS(D))
      IF(D) 80,90,90
80    TYPE 85,-P/2.,S
85    FORMAT(' X =',F12.5,' +-',F10.5,' I')
      GO TO 20
90    X1=-P/2.+S
      X2=-P/2.-S
      TYPE 95,X1,X2
95    FORMAT(' X =',F12.5/' X =',F12.5)
      GO TO 20
99    STOP
      END
